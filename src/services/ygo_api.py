import requests  # noqa: F401  (tests patch requests.get here; requests go through sources.fetch)
from datetime import datetime, timedelta
import json
try:
    import orjson
    HAS_ORJSON = True
except ImportError:
    HAS_ORJSON = False
import os
import asyncio
import gc
import tempfile
from mmap import ACCESS_READ, mmap
import uuid
import logging
try:
    import aiofiles
    HAS_AIOFILES = True
except ImportError:
    aiofiles = None
    HAS_AIOFILES = False
from typing import List, Optional, Callable, Dict, Any, FrozenSet, Iterable, Iterator, Mapping, Set, Tuple, Union
from src.core.models import ApiCard, ApiCardSet
from src.services.image_manager import image_manager
from src.services.yugipedia_service import yugipedia_service
from src.core.persistence import persistence
from src.core.audit import audit, audited
from src.core.actor_context import Actor, acting_as
from src.core import audit_snapshots
from src.core.file_locks import lock_for
from src.core.seen import check_seen
from src.core.utils import (
    generate_variant_id,
    normalize_set_code_format_safe,
    normalize_card_name,
)
from src.core.constants import RARITY_RANKING, RARITY_ABBREVIATIONS
from src.services import catalog_base, catalog_duplicates, catalog_migration, catalog_overlay, catalog_sets, unreleased
from src.services.catalog_base import Packed
from src.services.catalog_duplicates import DuplicatePasscodeError
from src.services.catalog_printings import PrintingStore
from src.services.catalog_corrections import correct_preview_rarities
from src.services.catalog_overlay import OverlayStore
import contextlib
import contextvars
import copy
import functools
import inspect
import random
import weakref
from src.services.async_utils import io_bound
from src.services.sources import fetch

API_URL = "https://db.ygoprodeck.com/api/v7/cardinfo.php"
SETS_API_URL = "https://db.ygoprodeck.com/api/v7/cardsets.php"
DATA_DIR = os.path.join(os.getcwd(), "data")
DB_DIR = os.path.join(DATA_DIR, "db")
SETS_FILE = os.path.join(DB_DIR, "sets.json")


def set_registry_path() -> str:
    """The set registry (see ``catalog_sets``), next to ``sets.json``."""
    return os.path.join(os.path.dirname(SETS_FILE), catalog_sets.FILENAME)

logger = logging.getLogger(__name__)

# The languages whose catalog write lock the current task holds (so nested service
# calls such as ensure_card_variant -> add_card_variant do not deadlock).
_HELD_CATALOGS: contextvars.ContextVar[FrozenSet[str]] = contextvars.ContextVar("openyugi_catalog_lock", default=frozenset())


MIGRATION_SETTING = "OPENYUGI_OVERLAY_MIGRATION"


def migration_deferred_by_setting() -> bool:
    """``OPENYUGI_OVERLAY_MIGRATION=defer``: no automatic overlay migration at startup (#612)."""
    return os.environ.get(MIGRATION_SETTING, "").strip().lower() == "defer"


def _download_upstream_cards(params: Dict[str, str], early: bool = False) -> List[ApiCard]:
    """The upstream cards with printings; the response body is dropped before returning."""
    response = fetch(API_URL, params, early=early)
    if response.status_code != 200:
        raise RuntimeError(f"API Error: {response.status_code}")
    raw = response.json().get("data", [])
    del response
    return [c for c in parse_cards_data(_drained(raw)) if c.card_sets]


def _read_cards_file(path: str) -> List[ApiCard]:
    with open(path, "rb") as f:
        body = f.read()
    raw = orjson.loads(body) if HAS_ORJSON else json.loads(body)
    del body
    return parse_cards_data(_drained(raw or []))


class _NoSuchEdit(Exception):
    """There is none of the own changes that were to be forgotten."""


class CatalogMigrationDeferred(RuntimeError):
    """The overlay migration needs the upstream database, which is unreachable."""


class VariantConflict(ValueError):
    """A variant change would make two variants the same printing."""

    def __init__(self, message: str, conflicts: List[Dict[str, Any]]):
        super().__init__(message)
        self.conflicts = conflicts


class CodeTaken(ValueError):
    """The code belongs to another set."""


def _catalog_mutation(func):
    """Run a catalog-changing service method under the per-language write lock."""
    signature = inspect.signature(func)

    @functools.wraps(func)
    async def wrapper(self, *args, **kwargs):
        bound = signature.bind(self, *args, **kwargs)
        bound.apply_defaults()
        language = bound.arguments.get("language") or "en"
        async with self._catalog_write(language):
            return await func(self, *args, **kwargs)

    return wrapper


def overlay_path() -> str:
    """Path of the catalog overlay (``data/db/overlay.json``), see ``catalog_overlay``."""
    return os.path.join(DB_DIR, catalog_overlay.OVERLAY_FILENAME)


def _drained(rows: List[Any]) -> Iterator[Any]:
    """The items in order, each let go as soon as the next is asked for: a list and what is made of it are never
    in memory together. The list is empty afterwards."""
    rows.reverse()
    while rows:
        yield rows.pop()


def parse_cards_data(data: Iterable[dict]) -> List[ApiCard]:
    # Normalize cached and downloaded rows alike before merging and applying owner edits.
    cards = [ApiCard(**c) for c in data]
    for card in cards:
        correct_preview_rarities(card)
    return cards


def _parse_json_bytes(raw: bytes) -> Any:
    if HAS_ORJSON:
        return orjson.loads(raw)
    return json.loads(raw.decode('utf-8'))


def _serialize_cards(cards: Iterable[ApiCard]) -> List[dict]:
    # Only the keys a card has: a load-and-save round trip keeps the file byte for byte (#637).
    return [c.model_dump(mode='json', by_alias=True, exclude_unset=True) for c in cards]

class YugiohService:
    def __init__(self):
        self._cards_cache: Dict[str, List[ApiCard]] = {}
        self.times_shown: Dict[str, int] = {}  # language -> how often its cards were changed or loaded
        self.duplicate_passcodes: Dict[str, List[int]] = {}  # #641: card ids listed more than once, per language
        self._cards_by_id: Dict[str, Dict[int, ApiCard]] = {}
        self._cards_by_name: Dict[str, Dict[str, ApiCard]] = {}
        self._cards_by_normalized_name: Dict[str, Dict[str, ApiCard]] = {}
        self._cards_by_passcode: Dict[str, Dict[str, ApiCard]] = {}
        self._variants_by_exact_set_code: Dict[str, Dict[str, List[Tuple[ApiCard, ApiCardSet]]]] = {}
        self._variants_by_format_safe_set_code: Dict[str, Dict[str, List[Tuple[ApiCard, ApiCardSet]]]] = {}
        self._set_card_counts: Dict[str, Dict[str, int]] = {}
        self._filter_metadata: Dict[str, Dict[str, List[str]]] = {}
        self._sets_cache: Dict[str, Dict[str, Any]] = {} # set_code_prefix -> {name, code, image, date, count}
        self._set_registry: Dict[str, Dict[str, Any]] = {}  # set id -> set, with the source's prefix (catalog_sets)
        self.skipped_unreleased: Dict[str, int] = {}  # printings the last full refresh did not take over, by language
        self._all_sets: List[Dict[str, Any]] = []  # every set, local prefix renames applied
        self._write_locks: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Dict[str, asyncio.Lock]]" = (
            weakref.WeakKeyDictionary()
        )
        self.overlay = OverlayStore(overlay_path)
        self.overlay_error: Optional[str] = None
        self._migration_tasks: Dict[str, "asyncio.Task[Any]"] = {}
        self._migrating: Set[str] = set()  # languages whose overlay migration works right now
        self._migrate_old_db_files()

    # ------------------------------------------------------------------ catalog writes

    @contextlib.asynccontextmanager
    async def _catalog_write(self, language: str = "en"):
        """Serialize catalog changes per language (re-entrant within one task). Who needs several takes them in
        alphabetical order."""
        held = _HELD_CATALOGS.get()
        if language in held:
            yield
            return
        loop = asyncio.get_running_loop()
        locks = self._write_locks.setdefault(loop, {})
        lock = locks.setdefault(language, asyncio.Lock())
        async with lock:
            token = _HELD_CATALOGS.set(held | {language})
            try:
                yield
            finally:
                _HELD_CATALOGS.reset(token)

    async def _record_overlay(self, language: str, mutate: Callable[[Dict[str, Any]], None],
                              summary: Optional[str] = None) -> None:
        """Record a local catalog change in the overlay (before the database save)."""
        await self._run_off_loop(self.overlay.update, language, mutate, summary=summary)

    def _apply_overlay_sync(self, language: str, cards: List[ApiCard],
                            preferred_ids: Optional[set] = None,
                            local_objects: Optional[set] = None) -> Dict[str, int]:
        """Apply the overlay on load. A damaged ``overlay.json`` falls back to the last
        good copy and is reported (``overlay_error``); loading never fails because of it."""
        if not self.overlay.exists() and not os.path.exists(self.overlay.last_good_path):
            self.overlay_error = None
            return {}
        doc, error = self.overlay.load_with_fallback()
        self.overlay_error = error
        if error:
            logger.error(f"Catalog overlay could not be read ({error}); using the last good copy.")
        lang_doc = doc["languages"].get(language)
        try:
            _, stats = catalog_overlay.apply_overlay(
                cards, lang_doc, preferred_ids=preferred_ids, local_objects=local_objects)
        except Exception as exc:  # loading the catalog must never fail because of the overlay
            self.overlay_error = f"Overlay could not be applied: {exc}"
            logger.error(self.overlay_error)
            return {"errors": 1}
        if stats.get("errors"):
            logger.error(f"{stats['errors']} catalog overlay entries could not be applied ({language}).")
        return stats

    def _strict_overlay(self) -> Dict[str, Any]:
        """The overlay for a refresh: raises ``OverlayError`` if ``overlay.json`` is damaged,
        so a refresh never silently drops local edits."""
        try:
            return self.overlay.load()
        except catalog_overlay.OverlayLost as exc:
            raise catalog_overlay.OverlayError(f"{exc} in data/db/overlay.json. Decide on the page Updates first.") from exc
        except Exception as exc:
            raise catalog_overlay.OverlayError(
                f"The catalog overlay (data/db/overlay.json) cannot be read: {exc}. "
                "Fix or restore it before refreshing, or local edits would be lost."
            ) from exc

    def _overlay_to_read(self) -> Dict[str, Any]:
        """For whatever only reads the own changes, like the update of the catalog: with a damaged file, or while a person
        has to decide about it, its last good copy. ``OverlayError`` if there is none, so an update never drops them."""
        doc, error = self.overlay.load_with_fallback()
        return doc if error is None or self.overlay.good_copy() is not None else self._strict_overlay()

    def get_overlay(self) -> Dict[str, Any]:
        """The whole overlay document (all languages), e.g. for backups."""
        return self.overlay.load()

    def _good_copy(self) -> Optional[Dict[str, Any]]:
        """For the message about a damaged file: from when the last good copy is, and what is missing in it."""
        doc = self.overlay.good_copy()
        if doc is None:
            return None
        try:
            missing = self.overlay.missing_in_good(doc)
        except (OSError, ValueError):
            missing = 0
        smaller = self.overlay.smaller()
        return {"at": doc["updated_at"], "missing": missing, "lost": smaller and smaller.lost, "cards": sum(len(one["cards"]) for one in doc["languages"].values())}

    async def use_good_overlay(self) -> Dict[str, str]:
        """The last good copy takes the place of a damaged ``overlay.json``. ``LookupError``: it is not damaged, or there
        is no copy. The answer is for :meth:`undo_good_overlay`."""
        doc = await self._run_off_loop(self.overlay.good_copy)
        if doc is None:
            raise LookupError("There is no good copy")
        done: Dict[str, str] = {}
        await self.import_overlay(doc, lambda: done.update(self.overlay.put_good_back()))
        return done

    async def keep_smaller_overlay(self, lost: int) -> Dict[str, str]:
        """What is missing in ``overlay.json`` is meant; ``lost`` is the number that the person has seen. ``LookupError``:
        there is nothing to decide, or something else. The answer is for :meth:`undo_good_overlay`."""
        found = await self._run_off_loop(self.overlay.smaller)
        if found is None:
            raise LookupError("There is nothing to decide")
        if found.lost != lost:
            raise LookupError("The file was changed meanwhile")
        done: Dict[str, str] = {}
        await self.import_overlay(found.doc, lambda: done.update(self.overlay.keep_smaller(found.doc)))
        return done

    async def undo_good_overlay(self, kept: str, used_at: str) -> None:
        """The damaged file again, or the question about what is missing. The good copy is shown."""
        async with contextlib.AsyncExitStack() as stack:
            for lang in sorted(self._cards_cache):
                await stack.enter_async_context(self._catalog_write(lang))
            await self._run_off_loop(self.overlay.put_damaged_back, kept, used_at)
            await self._run_off_loop(lambda: audit.record("catalog", "overlay", "undo", summary="Undo: decision about the file with the own card changes"))
            for lang in sorted(self._cards_cache) if self.overlay.unsaved else ():
                if os.path.exists(self._get_db_file(lang)):
                    await self.save_card_database(await self._reload_view(lang), lang)  # records the change
            self.overlay_error = await self._run_off_loop(self.overlay.damage)

    async def import_overlay(self, doc: Dict[str, Any], write: Optional[Callable[[], None]] = None) -> Dict[str, Any]:
        """Replace the overlay (e.g. from a backup) and apply it to every loaded language.

        The document is validated and applied to copies of the loaded databases
        first; ``overlay.json`` is replaced only if that succeeds. ``write`` replaces it instead.
        """
        normalized = catalog_overlay.validate_overlay(doc)
        languages = set(normalized["languages"]) | set(self._cards_cache)
        async with contextlib.AsyncExitStack() as stack:
            for lang in sorted(languages):
                await stack.enter_async_context(self._catalog_write(lang))

            def _dry_run() -> None:
                for lang, lang_doc in normalized["languages"].items():
                    base = [c.model_copy(deep=True) for c in self._cards_cache.get(lang, [])]
                    try:
                        _, stats = catalog_overlay.apply_overlay(base, copy.deepcopy(lang_doc))
                    except Exception as exc:
                        raise catalog_overlay.OverlayError(f"Overlay cannot be applied: {exc}") from exc
                    if stats.get("errors"):
                        raise catalog_overlay.OverlayError(
                            f"{stats['errors']} card entries of language {lang!r} cannot be applied")

            await self._run_off_loop(_dry_run)

            def _replace() -> None:
                with self.overlay.lock():
                    self.overlay.save(copy.deepcopy(normalized), summary="Catalog overlay imported", action="import")

            await self._run_off_loop(write or _replace)
            self.overlay_error = None
            for lang in sorted(languages):
                if lang in self._cards_cache and os.path.exists(self._get_db_file(lang)):
                    await self.save_card_database(await self._reload_view(lang), lang)  # records the change
        return catalog_overlay.summarize(normalized)

    def _rebuild_card_lookups(self, language: str, cards: List[ApiCard]) -> None:
        """Build O(1) lookup indexes referencing the cached card objects."""
        # Match the former linear-search behavior: when duplicate IDs or names
        # are present, the first card in the cached order is the lookup result.
        cards_by_id: Dict[int, ApiCard] = {}
        cards_by_name: Dict[str, ApiCard] = {}
        cards_by_normalized_name: Dict[str, ApiCard] = {}
        cards_by_passcode: Dict[str, ApiCard] = {}
        variants_by_exact_set_code: Dict[str, List[Tuple[ApiCard, ApiCardSet]]] = {}
        variants_by_format_safe_set_code: Dict[str, List[Tuple[ApiCard, ApiCardSet]]] = {}

        # Pass 1: Register base card IDs, names, passcodes, and set-code variant indexes
        for card in cards:
            cards_by_id.setdefault(card.id, card)
            cards_by_name.setdefault(card.name.lower(), card)

            norm_name = normalize_card_name(card.name)
            if norm_name:
                cards_by_normalized_name.setdefault(norm_name, card)

            if card.id is not None and card.id >= 0:
                passcode_str = f"{card.id:08d}"
                cards_by_passcode.setdefault(passcode_str, card)

            if card.card_sets:
                for card_set in card.card_sets:
                    if not card_set.set_code:
                        continue
                    exact_code = card_set.set_code.strip().upper()
                    if not exact_code:
                        continue
                    variants_by_exact_set_code.setdefault(exact_code, []).append((card, card_set))
                    fmt_key = normalize_set_code_format_safe(exact_code)
                    if fmt_key:
                        variants_by_format_safe_set_code.setdefault(fmt_key, []).append((card, card_set))

        # Pass 2: Register alternate-art image IDs -> base ApiCard (base IDs take precedence)
        for card in cards:
            if card.card_images:
                for img in card.card_images:
                    if img.id is not None:
                        cards_by_id.setdefault(img.id, card)
                        if img.id >= 0:
                            cards_by_passcode.setdefault(f"{img.id:08d}", card)
            if card.card_sets:
                for card_set in card.card_sets:
                    if card_set.image_id is not None:
                        cards_by_id.setdefault(card_set.image_id, card)

        self._cards_by_id[language] = cards_by_id
        self._cards_by_name[language] = cards_by_name
        self._cards_by_normalized_name[language] = cards_by_normalized_name
        self._cards_by_passcode[language] = cards_by_passcode
        self._variants_by_exact_set_code[language] = variants_by_exact_set_code
        self._variants_by_format_safe_set_code[language] = variants_by_format_safe_set_code

    def _ensure_lookups(self, language: str) -> None:
        if language in self._cards_cache and (
            language not in self._cards_by_id
            or language not in self._variants_by_exact_set_code
            or language not in self._variants_by_format_safe_set_code
            or language not in self._cards_by_passcode
            or language not in self._cards_by_normalized_name
        ):
            self._rebuild_card_lookups(language, self._cards_cache[language])

    def _iter_lookup_languages(self, language: str, fallback_languages: bool) -> List[str]:
        langs = [language]
        if fallback_languages:
            for cached_lang in self._cards_cache.keys():
                if cached_lang != language:
                    langs.append(cached_lang)
            for indexed_lang in self._cards_by_id.keys():
                if indexed_lang not in langs:
                    langs.append(indexed_lang)
        return langs

    def _rebuild_card_metadata(self, language: str, cards: List[ApiCard]) -> None:
        """Compile lightweight set counts and filter options in one database pass."""
        counts: Dict[str, int] = {}
        sets = set()
        monster_races = set()
        spell_trap_races = set()
        archetypes = set()

        for card in cards:
            prefixes = set()
            for card_set in card.card_sets:
                if not card_set.set_code:
                    continue
                prefix = card_set.set_code.split('-', 1)[0]
                prefixes.add(prefix.upper())
                sets.add(f"{card_set.set_name} | {prefix}")

            for prefix in prefixes:
                counts[prefix] = counts.get(prefix, 0) + 1

            if card.archetype:
                archetypes.add(card.archetype)
            if "Monster" in card.type:
                if card.race:
                    monster_races.add(card.race)
            elif "Spell" in card.type or "Trap" in card.type:
                if card.race:
                    spell_trap_races.add(card.race)

        self._set_card_counts[language] = counts
        self._filter_metadata[language] = {
            "available_sets": sorted(sets),
            "available_monster_races": sorted(monster_races),
            "available_st_races": sorted(spell_trap_races),
            "available_archetypes": sorted(archetypes),
            "available_card_types": ["Monster", "Spell", "Trap", "Skill"],
        }

    def _migrate_old_db_files(self):
        """Moves existing database files from data/ to data/db/."""
        if not os.path.exists(DB_DIR):
            os.makedirs(DB_DIR)

        # List of potential language files (or just scan)
        for filename in os.listdir(DATA_DIR):
            if filename.startswith("card_db") and filename.endswith(".json"):
                old_path = os.path.join(DATA_DIR, filename)
                new_path = os.path.join(DB_DIR, filename)
                if not os.path.exists(new_path):
                    try:
                        os.rename(old_path, new_path)
                        logger.info(f"Migrated {filename} to {DB_DIR}")
                    except OSError as e:
                        logger.error(f"Error migrating {filename}: {e}")

    def _get_db_file(self, language: str = "en") -> str:
        filename = "card_db.json" if language == "en" else f"card_db_{language}.json"
        return os.path.join(DB_DIR, filename)

    async def _run_off_loop(self, func: Callable, *args, **kwargs):
        """Runs a blocking callable in a worker thread, keeping the request's actor context."""
        return await io_bound(func, *args, **kwargs)

    @audited("Card database refresh")
    async def fetch_card_database(self, language: str = "en", early: bool = False) -> int:
        """Downloads the full database from the API, merges it with local data and
        applies the catalog overlay, so local edits survive the refresh. ``early``: see ``sources.fetch``.

        Raises ``OverlayError`` (and changes nothing) if the overlay is damaged and has no good copy."""
        async with self._catalog_write(language):
            try:
                return await self._fetch_card_database_locked(language, early)
            except (catalog_overlay.OverlayError, catalog_base.CatalogGuardError) as exc:
                audit.record("catalog", f"card_db/{language}", "refresh_failed", before=None, after=None,
                             summary=f"Card database refresh ({language}) stopped: {exc}",
                             metadata={"language": language, "error": str(exc)})
                raise

    async def _fetch_card_database_locked(self, language: str = "en", early: bool = False) -> int:
        # Without the own changes the refresh stops before anything changes.
        await self._run_off_loop(self._overlay_to_read)
        logger.info(f"Fetching card database for language: {language}")
        params = {"language": language} if language != "en" else {}
        # ``cards`` hands on the only reference, so that the download is gone from memory when it is no longer needed.
        cards = [await self._run_off_loop(_download_upstream_cards, params, early)]
        logger.info(f"Fetched {len(cards[0])} cards with printings from the API.")

        # One-time: move edits made before overlays existed into the overlay.
        if not await self._run_off_loop(self._is_migrated, language):
            set_dates = await self._set_dates()
            await self._run_off_loop(lambda: self._migrate_language_sync(
                language, self._local_cards(language), cards[0], set_dates))

        # The days of the sets, for what is not released yet (#631). A current list if possible, else the stored one.
        for force in (True, False):
            try:
                await self.fetch_all_sets(force_refresh=force)
                break
            except Exception as exc:
                logger.warning(f"Current set list unavailable for the refresh: {exc}")

        lang_doc = (await self._run_off_loop(self._overlay_to_read))["languages"].get(language)
        await self._store_refreshed(language, cards, lang_doc)
        return len(self._cards_cache[language])

    def _local_cards(self, language: str) -> List[ApiCard]:
        return parse_cards_data(_drained(self._local_rows(language)))

    def _local_rows(self, language: str) -> List[Dict[str, Any]]:
        """The stored base, or nothing if there is no valid file yet."""
        try:
            return self._read_db_file(language) or []
        except (FileNotFoundError, json.JSONDecodeError):
            logger.info("No valid local database found, starting fresh.")
            return []

    def _local_packed(self, language: str) -> Packed:
        """The same in the form the app stores cards in, without the whole file as objects."""
        try:
            with open(self._get_db_file(language), "rb") as handle:
                return Packed(_serialize_cards(parse_cards_data([c]))[0] for c in catalog_base.json_items(handle))
        except (FileNotFoundError, json.JSONDecodeError):
            return Packed()

    async def _store_refreshed(self, language: str, download: List[List[ApiCard]],
                               lang_doc: Optional[Dict[str, Any]]) -> None:
        """Merge a download into the base, check the result and swap it in. Nothing is written when the
        overlay cannot be applied or the guard finds that something local would be lost. ``download`` holds the
        cards; they are taken out of it."""
        def build() -> Tuple[List[ApiCard], Packed, Any, Any, Dict[str, int]]:
            # Catalogs that wait for their step are packed (JSON text), a quarter of the size of objects.
            fresh = Packed(_serialize_cards([c])[0] for c in _drained(download.pop()))
            shown = self._cards_cache.get(language)  # what the owner sees; as a second copy only if it is not loaded
            if shown is None:
                shown = self._view_of(_drained(self._local_rows(language)), lang_doc)[0]
            preferred_ids = {s.variant_id for c in shown for s in c.card_sets if s.variant_id}
            local = self._local_packed(language)
            local, baked = catalog_base.unbake(local, fresh, lang_doc)
            if baked:
                logger.info(f"Took local edits out of the base card database ({language}): {baked}")
            result = Packed()
            local_printings = set()
            find_release = unreleased.release_finder(self._set_registry, PrintingStore().announced())
            edited = (lang_doc or {}).get("cards") or {}
            skipped = 0

            def merge(mine: Optional[Dict[str, Any]], theirs: Optional[Dict[str, Any]]) -> None:
                nonlocal skipped
                ours = parse_cards_data([mine] if mine else [])
                from_file = {id(s) for c in ours for s in c.card_sets}
                fresh_cards = parse_cards_data([theirs] if theirs else [])
                # A printing that is not released yet is not taken over; one that is already here stays.
                for card in fresh_cards:
                    here = {(s.set_code, s.set_rarity) for c in ours for s in c.card_sets}
                    listed = card.card_sets
                    card.card_sets = [s for s in listed if (s.set_code, s.set_rarity) in here
                                      or not find_release(s.set_code, s.set_name, s.set_rarity)]
                    skipped += len(listed) - len(card.card_sets)
                    if listed and not card.card_sets and not mine and str(card.id) not in edited:
                        return  # a card that has only such printings comes when the first one is out
                merged, = self._merge_database_data(ours, fresh_cards)
                local_printings.update((len(result), k) for k, s in enumerate(merged.card_sets) if id(s) in from_file)
                result.append(_serialize_cards([merged])[0])

            for card in fresh:
                merge(local.get(card["id"]), card)
            for card in local:
                if card["id"] not in fresh:
                    merge(card, None)
            del fresh, local
            view, stats = self._view_of(result, lang_doc, preferred_ids, local_printings)
            if stats.get("errors"):
                raise catalog_overlay.OverlayError(f"{stats['errors']} overlay entries could not be applied")
            catalog_base.check_view(shown, view, lang_doc)
            if skipped:
                logger.info(f"Card database refresh ({language}): {skipped} printings are not released yet and were left out")
            self.skipped_unreleased[language] = skipped
            return view, result, *catalog_base.changed_cards(shown, view), stats

        try:
            view, body, before, after, stats = await self._run_off_loop(build)
        except (catalog_overlay.OverlayError, catalog_base.CatalogGuardError):
            raise
        except Exception as exc:
            raise catalog_overlay.OverlayError(f"Overlay could not be applied: {exc}") from exc
        if any(stats.values()):
            logger.info(f"Applied catalog overlay after refresh: {stats}")

        def swap() -> None:
            filepath = self._get_db_file(language)
            with lock_for(filepath):
                existed = os.path.exists(filepath)
                self._save_json_file(filepath, body.document())
                self.overlay.unsaved.pop(language, None)
                self._audit_catalog(language, before if existed else None, after)

        await self._run_off_loop(swap)
        self._publish_view(language, view)

    @staticmethod
    def _view_of(base: Iterable[Dict[str, Any]], lang_doc: Optional[Dict[str, Any]],
                 preferred_ids: Optional[set] = None,
                 local_printings: Optional[set] = None) -> Tuple[List[ApiCard], Dict[str, int]]:
        """Parse ``base`` and apply the overlay. ``local_printings``: positions (card, printing) that come from the
        local file and not from a download."""
        cards = parse_cards_data(base)
        local = {id(cards[n].card_sets[k]) for n, k in local_printings} if local_printings else None
        view, stats = catalog_overlay.apply_overlay(
            cards, copy.deepcopy(lang_doc), preferred_ids=preferred_ids, local_objects=local)
        return view, stats

    def _publish_view(self, language: str, cards: List[ApiCard]) -> None:
        self._cards_cache[language] = cards
        self._rebuild_card_lookups(language, cards)
        self._rebuild_card_metadata(language, cards)
        self.times_shown[language] = self.times_shown.get(language, 0) + 1

    async def baked_edits(self, language: str = "en") -> Dict[str, Any]:
        """Report local edits that are also written into the base file (#643). Changes nothing; the next
        refresh takes them out."""
        if not os.path.exists(self._get_db_file(language)):
            return {"language": language, "total": 0, "items": []}
        base = await self._read_db_file_async(language)
        lang_doc = await self._run_off_loop(self.overlay.language, language)
        items = await self._run_off_loop(catalog_base.find_baked, base, lang_doc)
        return {"language": language, "total": len(items), "items": items[:500]}

    # ------------------------------------------------------------------ overlay migration

    MIGRATION_RETRY_SECONDS = 900

    def _is_migrated(self, language: str) -> bool:
        lang_doc = self._overlay_to_read()["languages"].get(language) or {}
        return bool(lang_doc.get("migrated_at"))

    async def _set_dates(self) -> Dict[str, Optional[str]]:
        """Release date per set prefix (for telling deletions from new printings)."""
        try:
            await self.fetch_all_sets()
        except Exception as exc:
            logger.warning(f"Set list unavailable for the overlay migration: {exc}")
        return {code: (info or {}).get("date") for code, info in self._sets_cache.items()
                if isinstance(info, dict)}

    def _migrate_language_sync(self, language: str, local_cards: List[ApiCard],
                               upstream_cards: List[ApiCard], set_dates: Dict[str, Optional[str]]) -> Dict[str, Any]:
        """Derive the overlay from the local file (see ``catalog_migration``), keep a copy
        of the file and a report, and mark the language migrated. All or nothing."""
        with self.overlay.lock():
            doc = self._strict_overlay()
            existing = doc["languages"].get(language) or catalog_overlay.empty_language()
            if existing.get("migrated_at"):
                return self.migration_status(language)
            now = catalog_overlay.utc_now()
            migration: Dict[str, Any] = {"status": "done", "at": now, "attempts": (existing.get("migration") or {}).get("attempts", 0) + 1}
            derived = None
            if local_cards:
                copy_path = catalog_migration.keep_pre_migration_copy(self._get_db_file(language), DB_DIR)
                derived, items = catalog_migration.derive(local_cards, upstream_cards, set_dates, existing)
                trial = copy.deepcopy(existing)
                merged_ops = catalog_overlay.merge_derived(trial, derived)
                report = catalog_migration.build_report(
                    language, items, local_count=len(local_cards), upstream_count=len(upstream_cards),
                    copy_path=copy_path, db_dir=DB_DIR, merged_ops=merged_ops)
                catalog_migration.write_report(catalog_migration.report_path(DB_DIR, language), report)
                migration.update({"report": f"db/{catalog_migration.PRE_OVERLAY_DIRNAME}/migration_report_{language}.json",
                                  "counts": report["counts"], "needs_review": report["needs_review"],
                                  "operations_added": merged_ops})

            def mutate(lang_doc: Dict[str, Any]) -> None:
                if derived:
                    catalog_overlay.merge_derived(lang_doc, derived)
                lang_doc["migrated_at"] = now
                lang_doc["migration"] = migration

            self.overlay.update(language, mutate,
                                summary=f"Catalog overlay ({language}) derived from the local database")
            logger.info(f"Catalog overlay migration for {language}: {migration.get('operations_added', 0)} operations.")
            return self.migration_status(language)

    def _record_migration_deferred(self, language: str, error: str) -> None:
        def mutate(lang_doc: Dict[str, Any]) -> None:
            previous = lang_doc.get("migration") or {}
            lang_doc["migration"] = {"status": "deferred", "attempts": previous.get("attempts", 0) + 1,
                                     "last_error": error[:300], "last_attempt_at": catalog_overlay.utc_now()}

        self.overlay.update(language, mutate, summary=f"Catalog overlay migration ({language}) deferred: upstream unavailable")

    async def migrate_language(self, language: str = "en") -> Dict[str, Any]:
        """Run the one-time overlay migration for ``language`` now (downloads the upstream
        database). Raises ``CatalogMigrationDeferred`` when offline; nothing is written
        except the deferred status. Any other error is recorded as ``failed`` and raised."""
        try:
            return await self._migrate_language_now(language)
        except CatalogMigrationDeferred:
            raise
        except Exception as exc:
            await self._run_off_loop(self._record_migration_failed, language, str(exc))
            raise

    async def _migrate_language_now(self, language: str) -> Dict[str, Any]:
        async with self._catalog_write(language):
            if await self._run_off_loop(self._is_migrated, language):
                return await self._run_off_loop(self.migration_status, language)
            self._migrating.add(language)
            try:
                return await self._migrate_language_locked(language)
            finally:
                self._migrating.discard(language)

    async def _migrate_language_locked(self, language: str) -> Dict[str, Any]:
        db_file = self._get_db_file(language)
        if not os.path.exists(db_file):
            return await self._run_off_loop(self._migrate_language_sync, language, [], [], {})
        # Keep the pre-migration copy even if the download fails below.
        await self._run_off_loop(catalog_migration.keep_pre_migration_copy, db_file, DB_DIR)
        params = {"language": language} if language != "en" else {}
        try:
            upstream = await self._run_off_loop(_download_upstream_cards, params)
        except Exception as exc:
            await self._run_off_loop(self._record_migration_deferred, language, str(exc))
            raise CatalogMigrationDeferred(str(exc)) from exc
        # Peak memory (#612): only parsed cards stay alive, never the raw JSON next to them.
        local_cards = await self._run_off_loop(_read_cards_file, db_file)
        set_dates = await self._set_dates()
        try:
            return await self._run_off_loop(self._migrate_language_sync, language, local_cards, upstream, set_dates)
        finally:
            del local_cards, upstream
            gc.collect()

    def migration_status(self, language: str = "en") -> Dict[str, Any]:
        doc, error = self.overlay.load_with_fallback()
        lang_doc = doc["languages"].get(language) or {}
        migration = dict(lang_doc.get("migration") or {})
        status = migration.pop("status", None) or ("done" if lang_doc.get("migrated_at") else "pending")
        if language in self._migrating and status != "done":  # also with the setting, if it was started by hand
            status = "running"
        elif status == "pending" and migration_deferred_by_setting():
            status = "deferred"
            migration["deferred_by"] = f"{MIGRATION_SETTING}=defer"
        has_db = os.path.exists(self._get_db_file(language))
        path = catalog_migration.report_path(DB_DIR, language)
        available = os.path.exists(path)
        if available:
            # Counted against the current overlay and report, so resolved items drop out.
            try:
                pending = catalog_migration.pending_review(catalog_migration.read_report(path), lang_doc)
                migration["needs_review"] = pending["total"]
                migration["review"] = pending
            except (OSError, ValueError) as exc:
                logger.warning(f"Migration report unreadable: {exc}")
        return {"language": language, "status": status, "migrated_at": lang_doc.get("migrated_at"),
                **({"good_copy": self._good_copy()} if error else {}), "has_database": has_db, "overlay_error": error or self.overlay_error,
                "report_available": available, **migration}

    def migration_report(self, language: str = "en") -> Optional[Dict[str, Any]]:
        return catalog_migration.read_report(catalog_migration.report_path(DB_DIR, language))

    def database_languages(self) -> List[str]:
        if not os.path.isdir(DB_DIR):
            return []
        out = []
        for name in sorted(os.listdir(DB_DIR)):
            if name == "card_db.json":
                out.append("en")
            elif name.startswith("card_db_") and name.endswith(".json"):
                out.append(name[len("card_db_"):-len(".json")])
        return out

    async def start_overlay_migration(self) -> None:
        """At startup: migrate every language whose database predates the overlay, in the
        background, one language at a time (each one downloads and parses a whole upstream
        database), retrying every 15 minutes while upstream is unreachable.

        ``OPENYUGI_OVERLAY_MIGRATION=defer`` skips this: nothing is read or built, the
        status reads ``deferred`` and ``POST /api/v1/db/overlay/migration`` still runs it."""
        if migration_deferred_by_setting():
            logger.info(f"Catalog overlay migration deferred by {MIGRATION_SETTING}=defer")
            return
        if self._migration_tasks:
            return
        pending = []
        for language in self.database_languages():
            try:
                migrated = await self._run_off_loop(self._is_migrated, language)
            except catalog_overlay.OverlayError as exc:
                logger.error(f"Overlay migration not started: {exc}")
                return
            if not migrated:
                pending.append(language)
        if pending:
            # The task copies the context here, so its history entries show the system actor.
            with acting_as(Actor(kind="system", name="overlay-migration", source="system")):
                task = asyncio.create_task(self._migration_worker(pending))
            for language in pending:
                self._migration_tasks[language] = task

    async def _migration_worker(self, languages: List[str]) -> None:
        """Migrate ``languages`` one at a time. Each language stands alone (#618): one that
        fails is recorded as ``failed`` and the others still run; deferred ones (upstream
        unreachable) are retried after the rest, every 15 minutes."""
        pending = list(languages)
        try:
            while pending:
                retry = []
                for language in pending:
                    try:
                        await self.migrate_language(language)
                    except CatalogMigrationDeferred as exc:
                        logger.warning(f"Overlay migration ({language}) deferred, retrying later: {exc}")
                        retry.append(language)
                        continue
                    except Exception as exc:  # noqa: BLE001 - recorded, then the next language runs
                        logger.error(f"Overlay migration ({language}) failed: {exc}")  # status: failed
                    self._migration_tasks.pop(language, None)
                    gc.collect()
                pending = retry
                if pending:
                    await asyncio.sleep(self.MIGRATION_RETRY_SECONDS)
        finally:
            for language in languages:
                self._migration_tasks.pop(language, None)

    def _record_migration_failed(self, language: str, error: str) -> None:
        """Status ``failed`` with the error; the migration runs again at the next start or
        ``POST /api/v1/db/overlay/migration``. Nothing else is written."""
        def mutate(lang_doc: Dict[str, Any]) -> None:
            previous = lang_doc.get("migration") or {}
            lang_doc["migration"] = {"status": "failed", "attempts": previous.get("attempts", 0) + 1,
                                     "last_error": error[:300], "last_attempt_at": catalog_overlay.utc_now()}

        try:
            self.overlay.update(language, mutate, summary=f"Catalog overlay migration ({language}) failed")
        except Exception as exc:  # noqa: BLE001 - a damaged overlay file: the log has it
            logger.error(f"Could not record the failed overlay migration ({language}): {exc}")

    def _merge_database_data(self, local_cards: List[ApiCard], api_cards: List[ApiCard]) -> List[ApiCard]:
        """Merges API data into local data, preserving custom variants and IDs."""
        def printing_key(s: ApiCardSet) -> Tuple[str, ...]:
            # Without a set code, the set name tells two printings of a card apart (#619).
            code = (s.set_code or "").strip()
            return (code, s.set_rarity) if code else ("", s.set_rarity, catalog_sets.name_key(s.set_name))

        local_map = {c.id: c for c in local_cards}
        merged_list = []
        processed_card_ids = set()

        for api_card in api_cards:
            processed_card_ids.add(api_card.id)
            local_card = local_map.get(api_card.id)

            # Determine default image ID for this card (fallback if specific mapping missing)
            default_image_id = api_card.card_images[0].id if api_card.card_images else None

            if local_card:
                # Use API card as base for stats/text, but merge sets
                merged_card = api_card.model_copy() if hasattr(api_card, 'model_copy') else api_card.copy()

                # Normalize local sets in a single pass while grouping by (code, rarity).
                # Grouping uses lists because multiple alt-art variants can share code+rarity.
                local_default_img = (
                    local_card.card_images[0].id if local_card.card_images else default_image_id
                )
                local_sets_map: Dict[Tuple[str, ...], List[ApiCardSet]] = {}
                for s in local_card.card_sets:
                    if s.image_id is None:
                        s.image_id = local_default_img
                    if not s.variant_id:
                        s.variant_id = generate_variant_id(
                            local_card.id, s.set_code, s.set_rarity, s.image_id, s.set_name
                        )
                    key = printing_key(s)
                    local_sets_map.setdefault(key, []).append(s)

                merged_sets = []
                processed_local_sets = set()  # Track by variant_id

                for api_set in api_card.card_sets:
                    key = printing_key(api_set)
                    matching_local = local_sets_map.get(key)
                    if matching_local:
                        # Match found. Update all matching local sets with fresh price/info
                        # while keeping their IDs and image_ids.
                        for local_s in matching_local:
                            if local_s.variant_id in processed_local_sets:
                                continue

                            # Update mutable fields from API
                            local_s.set_price = api_set.set_price

                            # Keep local_s in merged list
                            merged_sets.append(local_s)
                            processed_local_sets.add(local_s.variant_id)
                    else:
                        # New set from API
                        if api_set.image_id is None:
                            api_set.image_id = default_image_id

                        api_set.variant_id = generate_variant_id(
                            api_card.id, api_set.set_code, api_set.set_rarity, api_set.image_id, api_set.set_name
                        )
                        merged_sets.append(api_set)

                # Add remaining local sets (custom or those not returned by API currently)
                for sets in local_sets_map.values():
                    for s in sets:
                        if s.variant_id not in processed_local_sets:
                            merged_sets.append(s)
                            processed_local_sets.add(s.variant_id)

                merged_card.card_sets = merged_sets
                merged_list.append(merged_card)
            else:
                # New card entirely
                for s in api_card.card_sets:
                    if s.image_id is None:
                        s.image_id = default_image_id

                    s.variant_id = generate_variant_id(
                        api_card.id, s.set_code, s.set_rarity, s.image_id, s.set_name
                    )
                merged_list.append(api_card)

        # Preserve any local cards that were NOT in the API (e.g. custom cards)
        for l_card in local_cards:
            if l_card.id not in processed_card_ids:
                l_default_img = l_card.card_images[0].id if l_card.card_images else None
                for s in l_card.card_sets:
                    if s.image_id is None:
                        s.image_id = l_default_img
                    if not s.variant_id:
                        s.variant_id = generate_variant_id(
                            l_card.id, s.set_code, s.set_rarity, s.image_id, s.set_name
                        )
                merged_list.append(l_card)

        return merged_list

    async def save_card_database(self, cards: List[ApiCard], language: str = "en"):
        """Saves the card database to disk."""
        self._publish_view(language, cards)

        if not cards:
            return

        await self._run_off_loop(self._save_view, cards, language)

    def _save_view(self, cards: List[ApiCard], language: str) -> None:
        """Write what ``cards`` (the view) changes in the base. Local edits stay in the overlay (#643):
        a save that only follows an overlay change leaves the file as it is and records the card changes."""
        filepath = self._get_db_file(language)
        with lock_for(filepath):
            base = self._read_json_file(filepath) if os.path.exists(filepath) else None
            doc, _ = self.overlay.load_with_fallback()
            lang_doc = doc["languages"].get(language)
            shown = _serialize_cards(cards)
            old_doc = self.overlay.unsaved.pop(language, lang_doc)
            before = None if base is None else catalog_base.render(base, old_doc, parse_cards_data)
            new_base = catalog_base.base_from_view(cards, base or [], lang_doc, parse_cards_data)
            if base is None or new_base != base:
                self._save_json_file(filepath, new_base)
            self._audit_catalog(language, before, shown)

    def _audit_catalog(self, language: str, before: Any, after: Any) -> None:
        try:
            audit_snapshots.record_catalog_change(language, before, after)
        except Exception as exc:  # auditing must never fail a completed save
            logger.error(f"Failed to audit card database save: {exc}")

    def _save_db_file(self, data, language: str = "en"):
        """Write the base card database (raw records, without local edits)."""
        if not os.path.exists(DB_DIR):
            os.makedirs(DB_DIR)

        filepath = self._get_db_file(language)
        with lock_for(filepath):
            before = audit_snapshots.read_json_document(filepath)
            self._save_json_file(filepath, data)
            self._audit_catalog(language, before, data)

    async def _reload_view(self, language: str) -> List[ApiCard]:
        """Build the view again from the base file and the overlay."""
        self._cards_cache.pop(language, None)
        return await self.load_card_database(language)

    @_catalog_mutation
    async def ensure_card_variant(self, card_id: int, set_code: str, set_rarity: str, image_id: Optional[int] = None, language: str = "en") -> bool:
        """
        Ensures a variant exists in the database. If not, adds it.
        Returns True if a new variant was added.
        """
        cards = await self.load_card_database(language)
        card = catalog_duplicates.single_card(cards, card_id)
        if not card: return False

        # Check if exists
        exists = False
        if card.card_sets:
            for s in card.card_sets:
                if s.set_code == set_code and s.set_rarity == set_rarity:
                    exists = True
                    break

        if not exists:
            # Resolve Set Name
            set_name = await self.get_set_name_by_code(set_code) or "Unknown Set"
            await self.add_card_variant(
                card_id=card_id,
                set_name=set_name,
                set_code=set_code,
                set_rarity=set_rarity,
                image_id=image_id,
                language=language
            )
            return True
        return False

    @audited("Add missing card variants")
    @_catalog_mutation
    async def ensure_card_variants(self, variants: List[Dict[str, Any]], language: str = "en") -> int:
        """
        Batch ensures variants exist.
        variants: List of dicts with keys: card_id, set_code, set_rarity, image_id (optional)
        """
        if not variants: return 0

        cards = await self.load_card_database(language)
        card_map = {c.id: c for c in cards}
        added_count = 0
        modified = False
        added: List[Tuple[int, ApiCardSet]] = []

        for v in variants:
            card_id = v.get('card_id')
            set_code = v.get('set_code')
            set_rarity = v.get('set_rarity')
            image_id = v.get('image_id')

            if not card_id or not set_code or not set_rarity: continue

            card = card_map.get(card_id)
            if not card: continue

            exists = False
            if card.card_sets:
                for s in card.card_sets:
                    if s.set_code == set_code and s.set_rarity == set_rarity:
                        exists = True
                        break

            if not exists:
                set_name = await self.get_set_name_by_code(set_code) or "Unknown Set"

                # Logic from add_card_variant but without immediate save
                # Resolve set_rarity_code
                set_rarity_code = None
                abbr = RARITY_ABBREVIATIONS.get(set_rarity)
                if abbr:
                    set_rarity_code = f"({abbr})"

                new_variant_id = str(uuid.uuid4())

                new_set = ApiCardSet(
                    variant_id=new_variant_id,
                    set_name=set_name,
                    set_code=set_code,
                    set_rarity=set_rarity,
                    set_rarity_code=set_rarity_code,
                    set_price="0.00",
                    image_id=image_id
                )

                card.card_sets.append(new_set)
                added.append((card_id, new_set))
                added_count += 1
                modified = True
                logger.info(f"Batch ensure: Added variant {set_code} to card {card_id}")

        if modified:
            def record(doc):
                for cid, variant in added:
                    catalog_overlay.record_variant_add(doc, cid, variant)
            await self._record_overlay(language, record, summary=f"Added {added_count} missing card variants")
            await self.save_card_database(cards, language)

        return added_count

    @audited("Add card variant")
    @_catalog_mutation
    async def add_card_variant(self, card_id: int, set_name: str, set_code: str, set_rarity: str,
                               set_rarity_code: Optional[str] = None, set_price: Optional[str] = None,
                               image_id: Optional[int] = None, language: str = "en",
                               origin: Optional[str] = None, variant_id: Optional[str] = None) -> Optional[ApiCardSet]:
        """
        Adds a new custom variant to a card in the database.
        Generates a unique variant_id using UUID to distinguish it from API-sourced variants.
        Returns the new ApiCardSet if successful, or None if a duplicate exists.
        ``variant_id``: the one a collection uses for this printing already. ``origin`` marks it as not confirmed, see ``catalog_overlay.record_variant_add``.
        """
        cards = await self.load_card_database(language)
        card = catalog_duplicates.single_card(cards, card_id)

        if not card:
            raise ValueError(f"Card with ID {card_id} not found.")

        # Check for duplicates (same set_code, rarity, and image_id)
        for existing in card.card_sets:
            same_img = (existing.image_id == image_id) or (existing.image_id is None and image_id is None)
            if existing.set_code == set_code and existing.set_rarity == set_rarity and same_img:
                logger.warning(f"Duplicate variant attempt: {set_code} / {set_rarity}")
                return None

        # Resolve set_rarity_code if missing
        if not set_rarity_code:
            abbr = RARITY_ABBREVIATIONS.get(set_rarity)
            if abbr:
                set_rarity_code = f"({abbr})"

        new_variant_id = variant_id or str(uuid.uuid4())

        new_set = ApiCardSet(
            variant_id=new_variant_id,
            set_name=set_name,
            set_code=set_code,
            set_rarity=set_rarity,
            set_rarity_code=set_rarity_code,
            set_price=set_price,
            image_id=image_id
        )

        await self._record_overlay(
            language, lambda doc: catalog_overlay.record_variant_add(doc, card_id, new_set, origin),
            summary=f"Added variant {set_code} ({set_rarity}) to card {card.name}",
        )
        card.card_sets.append(new_set)

        # Save updated database
        await self.save_card_database(cards, language)
        logger.info(f"Added new variant {new_variant_id} to card {card_id}")

        return new_set

    @audited("Edit card variant")
    @_catalog_mutation
    async def update_card_variant(self, card_id: int, variant_id: str,
                                  set_code: str, set_rarity: str, image_id: int,
                                  language: str = "en", cardmarket_url: Optional[str] = None) -> bool:
        """
        Updates an existing card variant in the database.
        Raises ``VariantConflict`` if the result would be the same printing (set code,
        rarity, artwork) as another variant of the card.
        """
        cards = await self.load_card_database(language)
        card = catalog_duplicates.single_card(cards, card_id)

        if not card:
            logger.error(f"Card {card_id} not found for update.")
            return False

        variant = next((v for v in card.card_sets if v.variant_id == variant_id), None)
        new_key = catalog_overlay._identity_key(set_code, set_rarity, image_id, variant.set_name if variant else None)
        clashes = [v for v in card.card_sets
                   if v.variant_id != variant_id and catalog_overlay._variant_key(v) == new_key]
        if clashes:
            raise VariantConflict(
                f"{card.name} already has {set_code} ({set_rarity}) with this artwork",
                [catalog_overlay.variant_dump(v) for v in clashes])
        if not variant:
            # If variant not found, assume we are creating a new one (e.g. from "No Set" state)
            logger.info(f"Variant {variant_id} not found for card {card_id}. Creating new variant.")

            new_id = str(uuid.uuid4())
            set_name = "Custom Set"

            # Attempt to resolve set name from global sets
            prefix = set_code.split('-')[0]
            set_info = await self.get_set_info(prefix)
            if set_info:
                set_name = set_info.get('name', set_name)

            # Resolve rarity code
            rarity_code = None
            abbr = RARITY_ABBREVIATIONS.get(set_rarity)
            if abbr:
                rarity_code = f"({abbr})"

            new_set = ApiCardSet(
                variant_id=new_id,
                set_name=set_name,
                set_code=set_code,
                set_rarity=set_rarity,
                set_rarity_code=rarity_code,
                image_id=image_id,
                cardmarket_url=cardmarket_url
            )
            await self._record_overlay(
                language, lambda doc: catalog_overlay.record_variant_add(doc, card_id, new_set),
                summary=f"Added variant {set_code} ({set_rarity}) to card {card.name}",
            )
            card.card_sets.append(new_set)

            await self.save_card_database(cards, language)
            logger.info(f"Added new variant {new_id} to card {card_id} (update fallback)")
            return True

        # Update fields (on a copy first, so the overlay is written before the database)
        original = variant.model_copy()
        updated = variant.model_copy()
        updated.set_code = set_code
        updated.set_rarity = set_rarity
        updated.image_id = image_id
        if cardmarket_url is not None:
            updated.cardmarket_url = cardmarket_url

        # Update rarity code
        abbr = RARITY_ABBREVIATIONS.get(set_rarity)
        if abbr:
            updated.set_rarity_code = f"({abbr})"

        # Attempt to refresh set_name from global sets if code changed
        prefix = set_code.split('-')[0]
        set_info = await self.get_set_info(prefix)
        if set_info:
            updated.set_name = set_info.get('name', updated.set_name)

        await self._record_overlay(
            language, lambda doc: catalog_overlay.record_variant_edit(doc, card_id, original, updated),
            summary=f"Edited variant {original.set_code} of card {card.name}",
        )
        for field_name in ("set_code", "set_rarity", "image_id", "cardmarket_url", "set_rarity_code", "set_name"):
            setattr(variant, field_name, getattr(updated, field_name))

        await self.save_card_database(cards, language)
        logger.info(f"Updated variant {variant_id} for card {card_id}")
        return True

    @audited("Change artwork of printings")
    @_catalog_mutation
    async def set_artwork(self, card_id: int, variant_ids: Iterable[str], image_id: int, as_new: bool = False,
                          language: str = "en") -> Dict[str, Any]:
        """Give several printings of a card this artwork, or add a printing with it beside each of them, in one save.
        Those that would be the same as another printing stay as they are and are named in ``skipped``."""
        cards = await self.load_card_database(language)
        card = catalog_duplicates.single_card(cards, card_id)
        if card is None:
            raise KeyError(card_id)
        wanted = set(variant_ids)
        chosen = [v for v in card.card_sets if v.variant_id in wanted]
        taken = {catalog_overlay._variant_key(v) for v in card.card_sets}
        done: List[Tuple[ApiCardSet, ApiCardSet]] = []
        skipped = []
        for printing in chosen:
            changed = printing.model_copy(update={"image_id": image_id, **({"variant_id": str(uuid.uuid4())} if as_new else {})})
            key = catalog_overlay._variant_key(changed)
            if key in taken:
                if printing.image_id != image_id or as_new:
                    skipped.append(printing)
                continue
            taken.add(key)
            if not as_new:
                taken.discard(catalog_overlay._variant_key(printing))
            done.append((printing, changed))

        def record(doc: Dict[str, Any]) -> None:
            for old, new in done:
                if as_new:
                    catalog_overlay.record_variant_add(doc, card_id, new)
                else:
                    catalog_overlay.record_variant_edit(doc, card_id, old, new)

        if done:
            await self._record_overlay(language, record, summary=f"Changed the artwork of {len(done)} printing(s) of {card.name}")
            for old, new in done:
                if as_new:
                    card.card_sets.append(new)
                else:
                    old.image_id = image_id
            await self.save_card_database(cards, language)
        return {"changed": len(done), "skipped": skipped}

    @audited("Delete card variant")
    @_catalog_mutation
    async def delete_card_variant(self, card_id: int, variant_id: str, language: str = "en") -> bool:
        """
        Deletes a specific variant from a card in the database.
        If the card has no variants left after deletion, the card itself is removed.
        """
        cards = await self.load_card_database(language)
        card = catalog_duplicates.single_card(cards, card_id)

        if not card:
            logger.error(f"Card {card_id} not found for deletion.")
            return False

        # Find and remove the variant
        removed = [v for v in card.card_sets if v.variant_id == variant_id]
        if not removed:
            logger.warning(f"Variant {variant_id} not found in card {card_id}.")
            return False
        remaining = [v for v in card.card_sets if v.variant_id != variant_id]
        new_count = len(remaining)

        def record(doc):
            catalog_overlay.record_variant_delete(doc, card_id, removed[0])
            if new_count == 0:
                catalog_overlay.forget_local_card(doc, card_id)

        await self._record_overlay(
            language, record, summary=f"Deleted variant {removed[0].set_code} of card {card.name}",
        )
        card.card_sets = remaining

        # If no variants left, remove the card entirely to prevent "NO SET" entries
        if new_count == 0:
            cards = [c for c in cards if c.id != card_id]
            logger.info(f"Card {card_id} removed because it has no variants left.")

        await self.save_card_database(cards, language)
        logger.info(f"Deleted variant {variant_id} from card {card_id}")
        return True

    async def set_variant_cardmarket_url(self, card_id: int, variant_id: str, url: str,
                                         language: str = "en") -> bool:
        return await self.set_variant_cardmarket_urls([(card_id, variant_id, url)], language) > 0

    @_catalog_mutation
    async def set_variant_cardmarket_urls(self, links: Iterable[Tuple[int, str, str]], language: str = "en") -> int:
        """Store the Cardmarket URLs of variants found by the price tools (derived data, not an
        overlay edit; the refresh keeps them on the local variants). Returns how many are new."""
        cards = await self.load_card_database(language)
        lang_doc = await self._run_off_loop(self.overlay.language, language)
        changed = 0
        for card_id, variant_id, url in links:
            card = catalog_duplicates.single_card(cards, int(card_id))
            variant = next((v for v in card.card_sets if v.variant_id == variant_id), None) if card else None
            if variant is None or variant.cardmarket_url == url:
                continue
            variant.cardmarket_url = url
            changed += 1
            op = (((lang_doc.get("cards") or {}).get(str(card_id)) or {}).get("variants") or {}).get(variant_id) or {}
            if op.get("op") == "add" or "cardmarket_url" in (op.get("data") or {}):  # the overlay holds this value
                await self._record_overlay(
                    language, lambda doc, card=str(card_id), one=variant_id, url=url:
                        doc["cards"][card]["variants"][one]["data"].update(cardmarket_url=url),
                    summary=f"Cardmarket link of {variant.set_code} ({card.name})")
        if changed:
            await self.save_card_database(cards, language)
        return changed

    @audited("Forget local card edits")
    @_catalog_mutation
    async def forget_card_edits(self, card_id: int, part: str = "fields", language: str = "en",
                                variant_id: Optional[str] = None) -> bool:
        """Drop the overlay's ``fields`` (text edits), ``variants`` or ``all`` for a card,
        or with ``variant_id`` only that variant's add, edit or deletion. The card shows its
        base values at once; a value an older version wrote into the base file (#643) goes with
        the next refresh.
        Custom cards are refused (``ValueError``): their record *is* the overlay entry,
        and dropping it would leave them out of backups; edit or delete them instead."""
        if part not in ("fields", "variants", "all"):
            raise ValueError("part must be fields, variants or all")
        found = {}

        def mutate(doc: Dict[str, Any]) -> None:
            cards = doc.get("cards") or {}
            entry = cards.get(str(card_id))
            if not entry:
                raise _NoSuchEdit
            if entry.get("card") is not None:
                raise ValueError("This is a custom card: its local record is the card itself. "
                                 "Edit its details or delete the card instead.")
            if variant_id is not None:
                if (entry.get("variants") or {}).pop(variant_id, None) is None:
                    raise _NoSuchEdit
                return
            keys = ["fields", "variants", "deleted"] if part == "all" else [part]
            if not [entry.pop(key) for key in keys if key in entry]:
                raise _NoSuchEdit

        what = f"variant {variant_id}" if variant_id else part
        try:
            await self._record_overlay(language, mutate, summary=f"Forgot local {what} edits of card {card_id}")
        except _NoSuchEdit:  # nothing is written, and nothing enters the history
            return False
        if os.path.exists(self._get_db_file(language)):
            await self.save_card_database(await self._reload_view(language), language)  # records the change
        return True

    @audited("Resolve possible deletions")
    @_catalog_mutation
    async def resolve_possible_deletions(self, ids: Optional[List[str]], action: str,
                                         language: str = "en") -> Dict[str, Any]:
        """Act on the migration report's possible deletions (decision D2).

        ``apply`` hides the printings (overlay tombstones, removed from the database),
        ``dismiss`` keeps them and marks the row reviewed, ``undo`` reverts an applied row
        (tombstones dropped, printings put back at once) or reopens a dismissed one.
        ``ids`` are report row ids; ``None`` means every row the action applies to.
        """
        if action not in ("apply", "dismiss", "undo"):
            raise ValueError("action must be apply, dismiss or undo")
        path = catalog_migration.report_path(DB_DIR, language)
        report = await self._run_off_loop(catalog_migration.read_report, path)
        rows = catalog_migration.possible_deletions(report)
        if not rows:
            raise KeyError("No possible deletions in the migration report")
        by_id = {row["id"]: row for row in rows}
        unknown = sorted(set(ids or []) - set(by_id))
        if unknown:
            raise KeyError(f"Unknown possible deletion ids: {', '.join(unknown[:5])}")
        eligible = {"apply": ("pending", "dismissed"), "dismiss": ("pending",), "undo": ("applied", "dismissed")}[action]
        chosen = [by_id[i] for i in ids] if ids is not None else rows
        chosen = [row for row in chosen if row.get("state", "pending") in eligible]
        if not chosen:
            return {"action": action, "changed": 0, "ids": []}

        def printings(row: Dict[str, Any]) -> List[Dict[str, Any]]:
            return row["printings"] if row["kind"] == "card" else [row]

        undo_applied = [row for row in chosen if action == "undo" and row.get("state") == "applied"]
        if action == "apply" or undo_applied:
            targets = chosen if action == "apply" else undo_applied

            def mutate(lang_doc: Dict[str, Any]) -> None:
                for row in targets:
                    for printing in printings(row):
                        if action == "apply":
                            catalog_overlay.record_variant_delete(
                                lang_doc, row["card_id"], catalog_migration.printing_variant(printing))
                        else:
                            entry = (lang_doc.get("cards") or {}).get(str(row["card_id"])) or {}
                            op = (entry.get("variants") or {}).get(printing["variant_id"])
                            if op and op.get("op") == "delete":
                                del entry["variants"][printing["variant_id"]]

            verb = "Applied" if action == "apply" else "Undid"
            await self._record_overlay(language, mutate,
                                       summary=f"{verb} {len(targets)} possible deletions from the migration report")
            cards = await self.load_card_database(language)
            by_card = {c.id: c for c in cards}
            for row in targets:
                card = by_card.get(row["card_id"])
                if action == "apply":
                    if card is None:
                        continue
                    gone = {p["variant_id"] for p in printings(row)}
                    keys = {catalog_overlay._identity_key(p["set_code"], p["set_rarity"], p.get("card_image_id"),
                                                          p.get("set_name"))
                            for p in printings(row)}
                    card.card_sets = [v for v in card.card_sets
                                      if v.variant_id not in gone and catalog_overlay._variant_key(v) not in keys]
                    if not card.card_sets:
                        cards.remove(card)
                        by_card.pop(card.id, None)
                    continue
                if card is None and row["kind"] == "card" and row.get("card"):
                    card = ApiCard.model_validate({**row["card"], "card_sets": []})
                    cards.append(card)
                    by_card[card.id] = card
                if card is None:
                    continue  # the next refresh brings it back
                present = {v.variant_id for v in card.card_sets} | {catalog_overlay._variant_key(v) for v in card.card_sets}
                for printing in printings(row):
                    variant = catalog_migration.printing_variant(printing)
                    if variant.variant_id not in present and catalog_overlay._variant_key(variant) not in present:
                        card.card_sets.append(variant)
            await self.save_card_database(cards, language)

        state = {"apply": "applied", "dismiss": "dismissed", "undo": "pending"}[action]
        now = catalog_overlay.utc_now()
        before_states = {row["id"]: row.get("state", "pending") for row in chosen}
        for row in chosen:
            row["state"] = state
            row["resolved_at"] = now if state != "pending" else None
        await self._run_off_loop(catalog_migration.write_report, path, report)
        # Apply and undo of applied rows change the overlay (recorded there); a dismissal or
        # reopening only changes the report, so it gets its own history entry.
        review_only = [row["id"] for row in chosen if row not in undo_applied] if action != "apply" else []
        if review_only:
            verb = "Dismissed" if action == "dismiss" else "Reopened"
            audit.record("catalog_overlay", language, f"possible_deletions_{action}",
                         before={i: before_states[i] for i in review_only[:200]},
                         after={i: state for i in review_only[:200]},
                         summary=f"{verb} {len(review_only)} possible deletions in the migration report",
                         metadata={"language": language, "action": action, "count": len(review_only),
                                   "ids": review_only[:200]})
        return {"action": action, "changed": len(chosen), "ids": [row["id"] for row in chosen]}

    @audited("Edit card")
    @_catalog_mutation
    async def update_card_fields(self, card_id: int, fields: Dict[str, Any], language: str = "en",
                                 expected: Optional[Dict[str, Any]] = None) -> ApiCard:
        """Edit card fields (name, text, stats, ...). Kept in the overlay, so the edit
        survives refreshes. Raises ``KeyError`` for an unknown card and ``ValueError``
        for fields that cannot be edited or values that do not validate, and
        ``ChangedMeanwhile`` if the card no longer has the ``expected`` values."""
        unknown = sorted(set(fields) - set(catalog_overlay.EDITABLE_CARD_FIELDS))
        if unknown:
            raise ValueError(f"Fields cannot be edited: {', '.join(unknown)}")
        cards = await self.load_card_database(language)
        card = catalog_duplicates.single_card(cards, card_id)
        if card is None:
            raise KeyError(card_id)
        current = card.model_dump(mode="json", by_alias=True)
        check_seen(expected, current)
        try:
            validated = ApiCard(**{**current, **fields})
        except Exception as exc:
            raise ValueError(f"Invalid card fields: {exc}") from None
        new_values = validated.model_dump(mode="json", by_alias=True)
        changed = {k: new_values.get(k) for k in fields if current.get(k) != new_values.get(k)}
        if not changed:
            return card
        await self._record_overlay(
            language, lambda doc: catalog_overlay.record_card_fields(doc, card_id, changed),
            summary=f"Edited card {card.name}: {', '.join(sorted(changed))}",
        )
        for key, value in changed.items():
            setattr(card, "def_" if key == "def" else key, getattr(validated, "def_" if key == "def" else key))
        await self.save_card_database(cards, language)
        logger.info(f"Edited card {card_id}: {sorted(changed)}")
        return card

    async def corrected_fields(self, card_id: int, language: str = "en") -> List[str]:
        """The fields of a card that have a local edit."""
        doc = await self._run_off_loop(self.overlay.language, language)
        return sorted(((doc.get("cards") or {}).get(str(card_id)) or {}).get("fields") or {})

    @audited("Undo of a card edit")
    @_catalog_mutation
    async def undo_card_fields(self, card_id: int, changed: Dict[str, Any], before: Dict[str, Any], corrected: List[str],
                               language: str = "en") -> ApiCard:
        """Put the values ``before`` an edit back. ``ValueError`` if the card is no longer as the edit left it."""
        cards = await self.load_card_database(language)
        card = catalog_duplicates.single_card(cards, card_id)
        if card is None:
            raise KeyError(card_id)
        current = card.model_dump(mode="json", by_alias=True)
        if any(current.get(name) != value for name, value in changed.items()):
            raise ValueError("The card was corrected again since, so this correction cannot be undone.")
        validated = ApiCard(**{**current, **before})
        await self._record_overlay(
            language, lambda doc: catalog_overlay.restore_card_fields(doc, card_id, before, corrected),
            summary=f"Undid the edit of card {validated.name}: {', '.join(sorted(before))}")
        for name in before:
            field = "def_" if name == "def" else name
            setattr(card, field, getattr(validated, field))
        await self.save_card_database(cards, language)
        return card

    @audited("Reviewed catalog update")
    @_catalog_mutation
    async def apply_reviewed_update(self, fields: Dict[int, Dict[str, Any]], new_cards: List[ApiCard],
                                    new_printings: List[Tuple[int, ApiCardSet]], language: str = "en",
                                    expected: Optional[Dict[int, Dict[str, Any]]] = None) -> Dict[str, Any]:
        """Apply selected items of a reviewed catalog update (#632) in one go: one overlay change and one
        save. Each item is checked against the catalog *now* (under the write lock): a field whose value is
        no longer ``expected`` or that has a local edit, a printing or card that is already there, is
        skipped as "changed since check". Returns counts, skipped items and an ``undo`` record for
        :meth:`undo_reviewed_update`."""
        cards = await self.load_card_database(language)
        by_id = {c.id: c for c in cards}
        # #641: a passcode listed twice is never changed here (it would reach only one copy).
        dup = set(catalog_duplicates.duplicate_ids(cards))
        skipped_dup = [{"card_id": cid, "reason": "duplicate passcode: merge the duplicates first"}
                       for cid in sorted(dup & (set(fields) | {c for c, _ in new_printings} | {c.id for c in new_cards}))]
        fields = {k: v for k, v in fields.items() if k not in dup}
        new_printings = [(c, v) for c, v in new_printings if c not in dup]
        new_cards = [c for c in new_cards if c.id not in dup]
        lang_now = await self._run_off_loop(self.overlay.language, language)
        local_fields = {int(cid): set((entry.get("fields") or {}))
                        for cid, entry in (lang_now.get("cards") or {}).items()}
        expected = expected or {}
        changed_fields: Dict[int, Dict[str, Any]] = {}
        skipped: List[Dict[str, Any]] = list(skipped_dup)
        before_cards: Dict[int, Dict[str, Any]] = {}

        def remember(card: ApiCard) -> None:
            before_cards.setdefault(card.id, card.model_dump(mode="json", by_alias=True, exclude_unset=True))

        for card_id, values in fields.items():
            card = by_id.get(card_id)
            unknown = set(values) - set(catalog_overlay.EDITABLE_CARD_FIELDS)
            if card is None or unknown:
                skipped.append({"card_id": card_id, "reason": "unknown card" if card is None else "not editable"})
                continue
            current = card.model_dump(mode="json", by_alias=True)
            stale = sorted(k for k in values if k in local_fields.get(card_id, set())
                           or (k in expected.get(card_id, {})
                               and (current.get(k) if current.get(k) != "" else None)
                               != (expected[card_id][k] if expected[card_id][k] != "" else None)))
            for key in stale:
                skipped.append({"card_id": card_id, "field": key, "reason": "changed since check"})
            values = {k: v for k, v in values.items() if k not in stale}
            if not values:
                continue
            try:
                validated = ApiCard(**{**current, **values})
            except Exception as exc:
                skipped.append({"card_id": card_id, "reason": f"invalid: {str(exc)[:120]}"})
                continue
            new_values = validated.model_dump(mode="json", by_alias=True)
            delta = {k: new_values.get(k) for k in values if current.get(k) != new_values.get(k)}
            if delta:
                remember(card)
                changed_fields[card_id] = delta
                for key in delta:
                    attr = "def_" if key == "def" else key
                    setattr(card, attr, getattr(validated, attr))
        added_cards = []
        for card in new_cards:
            if card.id in by_id:
                skipped.append({"card_id": card.id, "reason": "changed since check: card already there"})
                continue
            cards.append(card)
            by_id[card.id] = card
            added_cards.append(card)
        added_printings = []
        for card_id, variant in new_printings:
            card = by_id.get(card_id)
            if card is None:
                skipped.append({"card_id": card_id, "reason": "unknown card"})
                continue
            if any(s.set_code == variant.set_code and (s.set_rarity or "").lower() == (variant.set_rarity or "").lower()
                   and s.image_id == variant.image_id for s in card.card_sets):
                skipped.append({"card_id": card_id, "set_code": variant.set_code,
                                "reason": "changed since check: printing already there"})
                continue
            remember(card)
            card.card_sets.append(variant)
            added_printings.append((card_id, variant))
        if not (changed_fields or added_cards or added_printings):
            return {"fields": 0, "cards": 0, "printings": 0, "skipped": skipped, "undo": None}

        touched = sorted(set(changed_fields) | {c.id for c in added_cards} | {cid for cid, _ in added_printings})
        overlay_before: Dict[str, Any] = {}

        def record(doc: Dict[str, Any]) -> None:
            for cid in touched:
                entry = (doc.get("cards") or {}).get(str(cid))
                overlay_before[str(cid)] = copy.deepcopy(entry)
            for card_id, delta in changed_fields.items():
                catalog_overlay.record_card_fields(doc, card_id, delta)
            for card in added_cards:
                catalog_overlay.record_custom_card(doc, card)
                for variant in card.card_sets:
                    catalog_overlay.record_variant_add(doc, card.id, variant)
            for card_id, variant in added_printings:
                catalog_overlay.record_variant_add(doc, card_id, variant)

        counts = {"fields": sum(len(v) for v in changed_fields.values()), "cards": len(added_cards),
                  "printings": len(added_printings)}
        summary = (f"Reviewed catalog update ({language}): {counts['fields']} field(s), "
                   f"{counts['cards']} card(s), {counts['printings']} printing(s)")
        lang_after = await self._run_off_loop(lambda: self.overlay.update(language, record, summary=summary))
        await self.save_card_database(cards, language)
        logger.info(summary)
        undo = {"id": str(uuid.uuid4()), "language": language, "summary": summary, **counts,
                "cards_before": {str(k): v for k, v in before_cards.items()},
                "added_cards": [c.id for c in added_cards],
                "overlay_before": overlay_before,
                "overlay_after": {str(cid): copy.deepcopy((lang_after.get("cards") or {}).get(str(cid)))
                                  for cid in touched}}
        return {**counts, "skipped": skipped, "undo": undo}

    async def delete_reviewed_printing(self, card_id: int, variant_id: str, language: str = "en") -> Optional[Dict[str, Any]]:
        """Delete a printing. Returns what :meth:`undo_reviewed_update` needs to bring it back; ``None``: not there."""
        async def entry() -> Any:
            doc = await self._run_off_loop(self.overlay.language, language)
            return copy.deepcopy((doc.get("cards") or {}).get(str(card_id)))

        card = catalog_duplicates.single_card(await self.load_card_database(language), card_id)
        if card is None:
            return None
        whole, before = card.model_dump(mode="json", by_alias=True, exclude_unset=True), await entry()
        if not await self.delete_card_variant(card_id, variant_id, language):
            return None
        return {"id": str(uuid.uuid4()), "language": language, "summary": f"removed a printing of {card.name}", "added_cards": [],
                "cards_before": {str(card_id): whole}, "overlay_before": {str(card_id): before},
                "overlay_after": {str(card_id): await entry()}}

    @audited("Undo reviewed catalog update")
    @_catalog_mutation
    async def undo_reviewed_update(self, undo: Dict[str, Any], language: str = "en") -> Dict[str, Any]:
        """Revert one :meth:`apply_reviewed_update`: overlay entries and card values back to what they were,
        added cards and printings removed. A card changed again since the apply is left alone and reported."""
        cards = await self.load_card_database(language)
        lang_now = await self._run_off_loop(self.overlay.language, language)
        now_entries = lang_now.get("cards") or {}
        reverted, kept = [], []
        dup = {str(c) for c in catalog_duplicates.duplicate_ids(cards)}
        for cid, after in (undo.get("overlay_after") or {}).items():
            # #641: never restore a passcode that is listed twice (the restore would hit both copies).
            (reverted if now_entries.get(cid) == after and cid not in dup else kept).append(cid)
        if not reverted:
            return {"reverted": 0, "kept": kept}
        before = undo.get("overlay_before") or {}

        def record(doc: Dict[str, Any]) -> None:
            entries = doc.setdefault("cards", {})
            for cid in reverted:
                if before.get(cid) is None:
                    entries.pop(cid, None)
                else:
                    entries[cid] = copy.deepcopy(before[cid])

        added = {int(c) for c in undo.get("added_cards") or []}
        restore = {int(k): v for k, v in (undo.get("cards_before") or {}).items()}
        wanted = {int(c) for c in reverted}
        kept_cards = []
        for card in cards:
            if card.id in wanted and card.id in added:
                continue
            if card.id in wanted and card.id in restore:
                card = ApiCard(**restore[card.id])
            kept_cards.append(card)
        there = {card.id for card in cards}  # a card that lost its last printing is gone
        kept_cards += [ApiCard(**restore[cid]) for cid in sorted(wanted - added - there) if cid in restore]
        cards[:] = kept_cards
        await self._run_off_loop(lambda: self.overlay.update(
            language, record, summary=f"Undo: {undo.get('summary') or 'reviewed catalog update'}"))
        await self.save_card_database(cards, language)
        return {"reverted": len(reverted), "kept": kept}

    def _duplicate_merges_path(self) -> str:
        return os.path.join(DB_DIR, "duplicate_merges.json")

    async def duplicate_report(self, language: str = "en") -> Dict[str, Any]:
        """#641 dry run: duplicated passcodes, their copies (as in the file, before local edits), differences,
        printings and the merged card; ``shown_name`` / ``local_edit_shown`` where a local edit wins."""
        await self.load_card_database(language)
        raw = await self._read_db_file_async(language)
        copies = [ApiCard(**raw[i]) for i in self._raw_duplicate_positions(raw, None)]
        lang_doc = await self._run_off_loop(self.overlay.language, language)
        referenced = await self._run_off_loop(self._referenced_variant_ids)
        return await self._run_off_loop(
            catalog_duplicates.duplicate_report, copies, catalog_duplicates.load_yugipedia_cards(), lang_doc,
            language, referenced)

    @staticmethod
    def _raw_duplicate_positions(raw: Any, ids: Optional[List[int]]) -> List[int]:
        """Positions in the database file of every copy of a duplicated passcode (optionally only ``ids``)."""
        if not isinstance(raw, list):
            return []
        counts: Dict[Any, int] = {}
        for entry in raw:
            if isinstance(entry, dict):
                counts[entry.get("id")] = counts.get(entry.get("id"), 0) + 1
        wanted = None if ids is None else set(ids)
        return [i for i, entry in enumerate(raw) if isinstance(entry, dict) and counts.get(entry.get("id"), 0) > 1
                and (wanted is None or entry.get("id") in wanted)]

    def _referenced_variant_ids(self) -> set:
        """Variant ids the collections use (a merge never drops one of them)."""
        ids = set()
        try:
            for filename in persistence.list_collections():
                collection = persistence.load_collection(filename)
                for card in collection.cards:
                    ids.update(v.variant_id for v in card.variants if v.variant_id)
        except Exception as exc:  # a damaged collection must not block the report; it is logged
            logger.warning(f"Could not read collections for the duplicate merge: {exc}")
        return ids

    @audited("Merge duplicate passcodes")
    @_catalog_mutation
    async def merge_duplicate_passcodes(self, language: str = "en", ids: Optional[List[int]] = None) -> Dict[str, Any]:
        """#641: one card per passcode (see ``catalog_duplicates``). Works on the database file as stored
        (before local edits), so the undo record holds the base values; printings and artworks of every
        copy are kept, local edits in the overlay still apply on top. Overlay printing edits of a dropped
        printing move to the kept one with the same set code, rarity and artwork (or are reported as
        removed). Undo with :meth:`undo_duplicate_merge`."""
        await self.load_card_database(language)
        raw = await self._read_db_file_async(language)
        positions_all = self._raw_duplicate_positions(raw, ids)
        if not positions_all:
            return {"merged": 0, "merge_id": None}
        by_id: Dict[int, List[int]] = {}
        for i in positions_all:
            by_id.setdefault(raw[i]["id"], []).append(i)
        yp_cards = catalog_duplicates.load_yugipedia_cards()
        referenced = await self._run_off_loop(self._referenced_variant_ids)
        record = {"id": str(uuid.uuid4()), "language": language, "cards": []}
        for card_id in sorted(by_id):
            positions = by_id[card_id]
            copies = [raw[i] for i in positions]
            merged, decisions = catalog_duplicates.merge_copies(
                [ApiCard(**c) for c in copies], yp_cards.get(card_id), language, referenced)
            dropped = decisions.pop("printings_dropped", {})
            merged_raw = merged.model_dump(mode="json", by_alias=True, exclude_unset=True)
            record["cards"].append({"card_id": card_id, "positions": positions, "copies": copies,
                                    "merged": merged_raw, "decisions": decisions,
                                    "printings_dropped": dropped})
        drop = {i for entry in record["cards"] for i in entry["positions"][1:]}
        first = {entry["positions"][0]: entry["merged"] for entry in record["cards"]}
        new_raw = [first.get(i, c) for i, c in enumerate(raw) if i not in drop]
        await self._run_off_loop(self._repoint_overlay_variants, language, record)
        entries = (await self._run_off_loop(self.overlay.language, language)).get("cards") or {}
        for entry in record["cards"]:
            entry["local_edits"] = copy.deepcopy(entries.get(str(entry["card_id"])))
        await self._run_off_loop(self._save_db_file, new_raw, language)
        self._cards_cache.pop(language, None)
        await self.load_card_database(language)  # local edits apply on top, as on every start
        records = await self._run_off_loop(self._read_json_list, self._duplicate_merges_path())
        records.append(record)
        await self._run_off_loop(self._save_json_file, self._duplicate_merges_path(), records[-20:])
        dups = [e["card_id"] for e in record["cards"]]
        audit.record("catalog", f"card_db/{language}", "merge_duplicates", before=None, after=None,
                     summary=f"Merged {len(dups)} duplicate passcode(s) in the {language} card database",
                     metadata={"merge_id": record["id"], "card_ids": dups})
        return {"merged": len(dups), "merge_id": record["id"],
                "printings": {str(e["card_id"]): len(e["merged"].get("card_sets") or []) for e in record["cards"]},
                "overlay_printing_edits": {str(e["card_id"]): e["overlay_moves"]
                                           for e in record["cards"] if e["overlay_moves"]}}

    def _repoint_overlay_variants(self, language: str, record: Dict[str, Any]) -> None:
        """Move overlay printing edits of dropped variant ids to the kept variant id. An edit moves when the
        kept printing has none; anything else (an add of a printing the merged card already has, a delete,
        or a second edit) is removed and reported. Each card's overlay entry is kept before/after for undo."""
        def mutate(lang_doc: Dict[str, Any]) -> None:
            cards = lang_doc.setdefault("cards", {})
            for entry in record["cards"]:
                key = str(entry["card_id"])
                entry["overlay_before"] = copy.deepcopy(cards.get(key))
                entry["overlay_moves"] = []
                variants = (cards.get(key) or {}).get("variants") or {}
                for old_vid, kept_vid in entry["printings_dropped"].items():
                    op = variants.pop(old_vid, None)
                    if op is None:
                        continue
                    if op.get("op") == "edit" and kept_vid not in variants:
                        variants[kept_vid] = op
                        action = "moved"
                    else:
                        action = "removed"
                    entry["overlay_moves"].append({"variant_id": old_vid, "kept_variant_id": kept_vid,
                                                   "op": op.get("op"), "action": action})
        if not any(e["printings_dropped"] for e in record["cards"]):
            for entry in record["cards"]:
                entry["overlay_before"], entry["overlay_moves"] = None, []
                entry["overlay_after"] = None
            return
        lang_doc = self.overlay.update(language, mutate, summary="Merge duplicate passcodes: printing edits")
        for entry in record["cards"]:
            entry["overlay_after"] = copy.deepcopy(((lang_doc or {}).get("cards") or {}).get(str(entry["card_id"])))
            if not entry["overlay_moves"]:
                entry["overlay_before"] = entry["overlay_after"] = None  # untouched: nothing to undo

    def _restore_overlay_entries(self, language: str, entries: List[Dict[str, Any]]) -> None:
        def mutate(lang_doc: Dict[str, Any]) -> None:
            cards = lang_doc.setdefault("cards", {})
            for entry in entries:
                key = str(entry["card_id"])
                if entry.get("overlay_before") is None:
                    cards.pop(key, None)
                else:
                    cards[key] = copy.deepcopy(entry["overlay_before"])
        self.overlay.update(language, mutate, summary="Undo duplicate passcode merge: printing edits")

    @staticmethod
    def _read_json_list(path: str) -> List[Any]:
        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            return data if isinstance(data, list) else []
        except (OSError, ValueError):
            return []

    @audited("Undo duplicate passcode merge")
    @_catalog_mutation
    async def undo_duplicate_merge(self, merge_id: Optional[str] = None, language: str = "en") -> Dict[str, Any]:
        """Put the copies back where they were. A merged card changed since the merge is left alone (``kept``)."""
        records = await self._run_off_loop(self._read_json_list, self._duplicate_merges_path())
        open_records = [r for r in records if not r.get("undone") and r.get("language") == language]
        record = next((r for r in open_records if r["id"] == merge_id), None) if merge_id else (
            open_records[-1] if open_records else None)
        if record is None:
            raise LookupError("No duplicate merge to undo")
        await self.load_card_database(language)
        raw = await self._read_db_file_async(language)
        overlay_cards = (await self._run_off_loop(self.overlay.language, language) or {}).get("cards") or {}
        restored, kept, overlay_restore = [], [], []
        inserts: List[Tuple[int, Dict[str, Any]]] = []
        for entry in record["cards"]:
            index = next((i for i, c in enumerate(raw) if isinstance(c, dict) and c.get("id") == entry["card_id"]),
                         None)
            moved = bool(entry.get("overlay_moves"))
            edited = "local_edits" in entry and overlay_cards.get(str(entry["card_id"])) != entry["local_edits"]
            if index is None or edited or raw[index] != entry["merged"] or (
                    moved and overlay_cards.get(str(entry["card_id"])) != entry.get("overlay_after")):
                kept.append(entry["card_id"])
                continue
            raw[index] = entry["copies"][0]
            inserts.extend(zip(entry["positions"][1:], entry["copies"][1:]))
            if moved:
                overlay_restore.append(entry)
            restored.append(entry["card_id"])
        for pos, card in sorted(inserts, key=lambda x: x[0]):
            raw.insert(pos, card)
        if overlay_restore:
            await self._run_off_loop(self._restore_overlay_entries, language, overlay_restore)
        await self._run_off_loop(self._save_db_file, raw, language)
        self._cards_cache.pop(language, None)
        await self.load_card_database(language)
        record["undone"] = catalog_overlay.utc_now()
        await self._run_off_loop(self._save_json_file, self._duplicate_merges_path(), records)
        return {"restored": len(restored), "kept": kept, "merge_id": record["id"]}

    @audited("Add custom card")
    @_catalog_mutation
    async def create_custom_card(self, data: Dict[str, Any], language: str = "en") -> ApiCard:
        """Add a card that is not in the downloaded database. Without ``id`` a free id
        in the 900000000-999999999 range is used. Raises ``ValueError`` for invalid
        data or an id that is already taken."""
        cards = await self.load_card_database(language)
        payload = dict(data)
        payload.pop("card_sets", None)
        card_id = payload.get("id")
        existing_ids = {c.id for c in cards}
        if card_id is None:
            card_id = random.randint(900000000, 999999999)
            while card_id in existing_ids:
                card_id = random.randint(900000000, 999999999)
            payload["id"] = card_id
        elif card_id in existing_ids:
            raise ValueError(f"Card id {card_id} already exists")
        payload.setdefault("frameType", "normal")
        payload.setdefault("desc", "")
        try:
            card = ApiCard(**payload, card_sets=[])
        except Exception as exc:
            raise ValueError(f"Invalid card: {exc}") from None
        await self._record_overlay(
            language, lambda doc: catalog_overlay.record_custom_card(doc, card),
            summary=f"Added custom card {card.name}",
        )
        cards.append(card)
        await self.save_card_database(cards, language)
        logger.info(f"Added custom card {card.id} ({card.name})")
        return card

    @audited("Delete card")
    @_catalog_mutation
    async def delete_card(self, card_id: int, language: str = "en") -> bool:
        """Remove a card and all its printings; it stays removed after refreshes."""
        cards = await self.load_card_database(language)
        card = catalog_duplicates.single_card(cards, card_id)
        if card is None:
            return False

        def record(doc):
            entry = (doc.get("cards") or {}).get(str(card_id)) or {}
            if entry.get("card") is not None:
                catalog_overlay.forget_local_card(doc, card_id)
            else:
                catalog_overlay.record_card_delete(doc, card_id)

        await self._record_overlay(language, record, summary=f"Deleted card {card.name}")
        await self.save_card_database([c for c in cards if c.id != card_id], language)
        logger.info(f"Deleted card {card_id}")
        return True

    async def get_database_counts(self, language: str = "en") -> Tuple[int, int]:
        if language in self._cards_cache:
            cards = self._cards_cache[language]
            return len(cards), sum(len(c.card_sets) for c in cards)

        db_file = self._get_db_file(language)

        if not os.path.exists(db_file):
            logger.info(f"Database file not found: {db_file}. Fetching from API.")
            await self.fetch_card_database(language)

        if os.path.exists(db_file):
            data = await self._read_db_file_async(language)
            if isinstance(data, list):
                unique = len(data)
                variants = sum(len(c.get('card_sets', [])) for c in data if isinstance(c, dict))
                return unique, variants
        return 0, 0

    async def load_card_database(self, language: str = "en") -> List[ApiCard]:
        """Loads the database from disk. If missing, fetches it."""
        if language in self._cards_cache:
            return self._cards_cache[language]

        db_file = self._get_db_file(language)

        if not os.path.exists(db_file):
            logger.info(f"Database file not found: {db_file}. Fetching from API.")
            await self.fetch_card_database(language)

        if language not in self._cards_cache and os.path.exists(db_file):
             logger.info(f"Loading database from disk: {db_file}")
             # Read asynchronously and parse off the event loop
             data = await self._read_db_file_async(language)
             parsed_cards = await self._run_off_loop(parse_cards_data, _drained(data))
             dups = catalog_duplicates.duplicate_ids(parsed_cards)
             self.duplicate_passcodes[language] = dups
             if dups:
                 logger.warning(f"Card database ({language}) lists {len(dups)} passcode(s) more than once: "
                                f"{dups[:10]}. Edits and updates of these cards are refused until they are "
                                "merged (POST /api/v1/db/duplicates/merge).")
             # Local edits win over the file (e.g. a database restored from an old copy).
             stats = await self._run_off_loop(self._apply_overlay_sync, language, parsed_cards)
             if stats and any(stats.values()):
                 logger.info(f"Applied catalog overlay on load: {stats}")

             self._publish_view(language, parsed_cards)
             logger.info(f"Loaded {len(parsed_cards)} cards.")

        return self._cards_cache.get(language, [])

    def may_hold_printing(self, language: str, variant_id: str) -> bool:
        """Whether loading a language could find this printing. Looks at the files only: a loaded catalog stays in
        memory, so a question about something unknown must not load one."""
        if language in self._cards_cache:
            return True
        quoted = json.dumps(variant_id)
        if quoted in json.dumps(self._overlay_to_read()["languages"].get(language)):
            return True
        try:
            with open(self._get_db_file(language), "rb") as handle, mmap(handle.fileno(), 0, access=ACCESS_READ) as text:
                # Old files hold printings without an id; those get theirs when loading.
                return text.find(quoted.encode()) >= 0 or text.find(b'"variant_id":null') >= 0 or text.find(b'"variant_id"') < 0
        except (OSError, ValueError):  # no file, or an empty one
            return False

    async def _read_db_file_async(self, language: str = "en") -> Any:
        db_file = self._get_db_file(language)
        return await self._read_json_file_async(db_file)

    async def _read_json_file_async(self, filepath: str) -> Any:
        """Reads a JSON file asynchronously via aiofiles and parses off the event loop."""
        if HAS_AIOFILES:
            async with aiofiles.open(filepath, 'rb') as f:
                raw = await f.read()
            return await self._run_off_loop(_parse_json_bytes, raw)
        return await self._run_off_loop(self._read_json_file, filepath)

    def _read_db_file(self, language: str = "en"):
        db_file = self._get_db_file(language)
        return self._read_json_file(db_file)

    def _read_json_file(self, filepath: str) -> Any:
        """Reads a JSON file using orjson if available, otherwise json. Blocks."""
        if HAS_ORJSON:
            with open(filepath, 'rb') as f:
                return orjson.loads(f.read())
        else:
            with open(filepath, 'r', encoding='utf-8') as f:
                return json.load(f)

    def _save_sets_file(self, data: Dict[str, Any]) -> None:
        """Save ``sets.json`` (set names, dates, images) and record what changed."""
        with lock_for(SETS_FILE):
            before = audit_snapshots.read_json_document(SETS_FILE)
            self._save_json_file(SETS_FILE, data)
            try:
                audit_snapshots.record_set_list_change(before, data)
            except Exception as exc:  # auditing must never fail a completed save
                logger.error(f"Failed to audit set list save: {exc}")

    def _save_json_file(self, filepath: str, data: Any):
        """Atomically saves a document as JSON; an iterator gives the text in parts. Blocks."""
        abs_path = os.path.abspath(filepath)
        directory = os.path.dirname(abs_path)
        os.makedirs(directory, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(prefix='.openyugi-json-', suffix='.tmp', dir=directory)
        try:
            with os.fdopen(fd, 'wb') as f:
                if isinstance(data, Iterator):
                    f.writelines(data)
                elif HAS_ORJSON:
                    f.write(orjson.dumps(data))
                else:
                    f.write(json.dumps(data, separators=(',', ':')).encode('utf-8'))  # as compact as orjson
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, abs_path)
        except Exception:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError as cleanup_err:
                    logger.warning(f"Failed to remove temporary file {tmp_path}: {cleanup_err}")
            raise

    def get_card(self, card_id: int, language: str = "en") -> Optional[ApiCard]:
        self._ensure_lookups(language)
        return self._cards_by_id.get(language, {}).get(card_id)

    def get_card_index(self, language: str = "en") -> Dict[int, ApiCard]:
        """Return the shared read-only-by-convention ID index for a loaded language."""
        self._ensure_lookups(language)
        return self._cards_by_id.get(language, {})

    def search_by_name(self, name: str, language: str = "en") -> Optional[ApiCard]:
        self._ensure_lookups(language)
        return self._cards_by_name.get(language, {}).get(name.lower())

    def lookup_card_by_id_or_image(
        self,
        card_or_image_id: int,
        language: str = "en",
        fallback_languages: bool = True,
    ) -> Optional[ApiCard]:
        """O(1) lookup by base card ID or alt-art image ID with optional cross-language fallback."""
        for lang in self._iter_lookup_languages(language, fallback_languages):
            self._ensure_lookups(lang)
            card = self._cards_by_id.get(lang, {}).get(card_or_image_id)
            if card is not None:
                return card
        return None

    def lookup_by_exact_set_code(
        self,
        set_code: str,
        language: str = "en",
        fallback_languages: bool = True,
    ) -> List[Tuple[ApiCard, ApiCardSet]]:
        """O(1) lookup of (ApiCard, ApiCardSet) variants by exact uppercase set code."""
        if not set_code:
            return []
        key = set_code.strip().upper()
        for lang in self._iter_lookup_languages(language, fallback_languages):
            self._ensure_lookups(lang)
            hits = self._variants_by_exact_set_code.get(lang, {}).get(key)
            if hits:
                return list(hits)
        return []

    def lookup_by_format_safe_set_code(
        self,
        set_code: str,
        language: str = "en",
        fallback_languages: bool = True,
    ) -> List[Tuple[ApiCard, ApiCardSet]]:
        """O(1) format-safe set code lookup (separates 2-letter, 1-letter legacy, and 0-letter codes)."""
        if not set_code:
            return []
        key = normalize_set_code_format_safe(set_code)
        if not key:
            return []
        for lang in self._iter_lookup_languages(language, fallback_languages):
            self._ensure_lookups(lang)
            hits = self._variants_by_format_safe_set_code.get(lang, {}).get(key)
            if hits:
                return list(hits)
        return []

    def lookup_by_passcode(
        self,
        passcode: Union[str, int],
        language: str = "en",
        fallback_languages: bool = True,
    ) -> Optional[ApiCard]:
        """O(1) lookup by 8-digit card passcode (zero-padded string or int)."""
        if passcode is None:
            return None
        raw = str(passcode).strip()
        if not raw.isdigit():
            return None
        key = raw.zfill(8)
        for lang in self._iter_lookup_languages(language, fallback_languages):
            self._ensure_lookups(lang)
            card = self._cards_by_passcode.get(lang, {}).get(key)
            if card is not None:
                return card
        return None

    def lookup_by_normalized_name(
        self,
        name: str,
        language: str = "en",
        fallback_languages: bool = True,
    ) -> Optional[ApiCard]:
        """O(1) lookup by normalized lowercase alphanumeric card name across loaded languages."""
        norm = normalize_card_name(name)
        if not norm:
            return None
        for lang in self._iter_lookup_languages(language, fallback_languages):
            self._ensure_lookups(lang)
            card = self._cards_by_normalized_name.get(lang, {}).get(norm)
            if card is not None:
                return card
        return None

    async def get_filter_metadata(self, language: str = "en") -> Dict[str, List[str]]:
        """Return pre-compiled dropdown options for the loaded card database."""
        cards = await self.load_card_database(language)
        if language not in self._filter_metadata:
            self._rebuild_card_metadata(language, cards)
        return self._filter_metadata[language]

    # Forwarding image manager calls
    async def get_image_path(self, card_id: int, language: str = "en", high_res: bool = False) -> Optional[str]:
        # Image URLs might be same across languages usually (Japanese art exists but usually handled by alt IDs)
        # We look up card in cache to get image URL
        card = self.get_card(card_id, language)
        if not card or not card.card_images:
            return None

        # Use first image
        url = card.card_images[0].image_url if high_res else card.card_images[0].image_url_small
        return await image_manager.ensure_image(card_id, url, high_res=high_res)

    async def ensure_images_for_cards(self, cards: List[ApiCard]):
        """Ensures images exist for the specified list of cards (using default artwork)."""
        url_map = {}
        for card in cards:
            if card.card_images:
                 url_map[card.id] = card.card_images[0].image_url_small

        await image_manager.download_batch(url_map, concurrency=10)

    # --- Global Sets Logic ---

    async def fetch_all_sets(self, force_refresh=False):
        """Fetches the global set list from the API and caches it."""
        if self._sets_cache and not force_refresh:
            return

        # Try load from disk if not forcing refresh
        if not force_refresh and os.path.exists(SETS_FILE):
             try:
                 data = await self._read_json_file_async(SETS_FILE)

                 if data:
                     # Validate structure - check if values are strings (old format) or dicts (new format)
                     first_val = next(iter(data.values())) if data else None
                     if isinstance(first_val, str):
                         logger.info("Old sets cache format detected. Migrating...")
                         force_refresh = True # Force fetch to update
                     else:
                        self._sets_cache = data
                        await self._run_off_loop(self._load_set_registry)
                        return
             except Exception as e:
                 logger.error(f"Error reading sets file: {e}")

        logger.info("Fetching global card sets from API...")
        response = await self._run_off_loop(fetch, SETS_API_URL)

        if response.status_code == 200:
            await self.store_set_list(response.json())
        else:
            logger.error(f"Failed to fetch sets: {response.status_code}")

    # Sets have a real id (``catalog_sets``): the registry keeps every set the sources list, with the
    # source's prefix; ``_all_sets`` and the prefix index ``_sets_cache`` / ``sets.json`` are built from it
    # with the local prefix renames applied.

    async def store_set_list(self, rows: List[Dict[str, Any]]) -> int:
        """Merge a downloaded set list (YGOPRODeck ``cardsets``) into the registry and save it."""
        incoming = [{"name": s.get("set_name"), "code": s.get("set_code"), "image": s.get("set_image"),
                     "date": s.get("tcg_date"), "count": s.get("num_of_cards", 0)}
                    for s in rows if s.get("set_code") and s.get("set_name")]
        if not incoming:
            raise ValueError("The downloaded set list is empty")

        def merge() -> None:
            if not self._set_registry:
                self._load_set_registry()
            self._set_registry = catalog_sets.merge(self._set_registry, incoming)
            self._rebuild_set_views()
            self._save_set_registry()

        try:
            await self._run_off_loop(merge)
        except OSError as e:
            logger.error(f"Error saving sets file: {e}")
        return len(incoming)

    def _load_set_registry(self) -> None:
        """Read the registry, or start one from ``sets.json``; then rebuild the list and index."""
        path = set_registry_path()
        doc = None
        try:
            if os.path.exists(path):
                doc = self._read_json_file(path)
        except (OSError, ValueError) as exc:
            logger.error(f"Set registry unreadable, starting from sets.json: {exc}")
        sets = doc.get("sets") if isinstance(doc, dict) else None
        index = self._sets_cache
        if not index and os.path.exists(SETS_FILE):
            index = self._read_json_file(SETS_FILE)
        if isinstance(sets, dict) and sets:
            self._set_registry = sets
        elif isinstance(index, dict) and all(isinstance(v, dict) for v in index.values()):
            self._set_registry = catalog_sets.from_prefix_index(index)
        if self._set_registry:
            self._rebuild_set_views()
            from src.services.set_picture_files import name_by_id

            name_by_id(self._all_sets, os.path.dirname(os.path.dirname(os.path.abspath(SETS_FILE))))

    def source_set_names(self, language: str = "en") -> Dict[Tuple[str, str], str]:
        """What the sources call the sets that somebody gave another name; see ``catalog_overlay.source_names``."""
        return catalog_overlay.source_names(self.overlay.load_with_fallback()[0]["languages"].get(language, {}).get("set_rules") or [])

    def _rebuild_set_views(self) -> None:
        doc, _ = self.overlay.load_with_fallback()
        rules = {lang: d.get("set_rules") or [] for lang, d in doc["languages"].items()}
        self._all_sets, index = catalog_sets.view(self._set_registry, rules, self.database_languages())
        self._sets_cache = {code: dict(entry) for code, entry in index.items()}

    def _save_set_registry(self) -> None:
        self._save_json_file(set_registry_path(), {"schema_version": catalog_sets.SCHEMA_VERSION,
                                                   "sets": self._set_registry})
        self._save_sets_file(catalog_sets.index_document(self._sets_cache))

    def _refresh_set_views(self) -> None:
        """After a prefix rename: the list and ``sets.json`` follow (#589)."""
        if not self._set_registry:
            self._load_set_registry()
        if self._set_registry:
            self._rebuild_set_views()
            self._save_set_registry()

    def _find_set(self, ref: str) -> Optional[Dict[str, Any]]:
        if catalog_sets.is_set_id(ref):
            return next((s for s in self._all_sets if s["id"] == ref), None)
        return self._sets_cache.get(ref.split("-")[0])

    def _sets_under(self, code: str, cards: List[ApiCard]) -> List[Tuple[set, str]]:
        """``(its names, what it is called)`` of every set with this code, the primary one first: of the list and of the printings."""
        if not self._all_sets:
            self._load_set_registry()  # only what is here: no download for a change by hand
        code, key = code.upper(), catalog_sets.name_key
        entries = sorted((s for s in self._all_sets if str(s.get("code") or "").upper() == code),
                         key=lambda s: not s.get("primary"))
        found = [({key(n) for n in (s.get("name"), s.get("source_name"), *(s.get("names") or [])) if n}, s.get("name")) for s in entries]
        listed = set().union(*(names for names, _ in found))
        for card in cards:
            for p in card.card_sets or []:
                if (p.set_code or "").split("-")[0].upper() == code and p.set_name and key(p.set_name) not in listed:
                    listed.add(key(p.set_name))
                    found.append(({key(p.set_name)}, p.set_name))
        return found

    async def refuse_new_set_under_taken_code(self, set_code: str, set_name: str, language: str = "en") -> None:
        """``CodeTaken`` if ``set_name`` would be a new set with the code of another one."""
        cards = await self.load_card_database(language)
        code = set_code.split("-")[0].upper()
        there = self._sets_under(code, cards)
        # "Alpha: Special Edition" is a part of "Alpha" and has its code.
        if there and not any(catalog_sets.name_key(set_name) in names or catalog_sets.belongs_to(set_name, name)
                             for names, name in there):
            raise CodeTaken(f"{code} is the code of {there[0][1]}")

    async def get_set_name_by_code(self, set_code: str) -> Optional[str]:
        """
        Resolves a full set code (e.g. 'BP02-DE137' or 'BP02') to its set name (e.g. 'Battle Pack 2').
        Uses the global sets cache.
        """
        await self.fetch_all_sets()

        entry = self._find_set(set_code)
        if isinstance(entry, dict):
            return entry.get("name")
        elif isinstance(entry, str): # Fallback/Legacy
            return entry
        return None

    async def get_set_info(self, set_code: str) -> Optional[Dict[str, Any]]:
        """Retrieves full metadata for a set by code prefix or set id."""
        await self.fetch_all_sets()
        entry = self._find_set(set_code)
        if isinstance(entry, dict):
            return entry
        return None

    async def get_all_sets_info(self) -> List[Dict[str, Any]]:
        """Every set, also those that share a prefix (``primary``: the one the prefix alone stands for)."""
        await self.fetch_all_sets()
        if self._all_sets:
            return [dict(entry) for entry in self._all_sets]
        return list(self._sets_cache.values())

    def set_matcher(self) -> catalog_sets.SetMatcher:
        """Tells the sets of a shared prefix apart (``set_id(code, set name)``)."""
        return catalog_sets.SetMatcher(self._all_sets or [
            {**entry, "code": code} for code, entry in self._sets_cache.items() if isinstance(entry, dict)])

    async def get_set_counts_by_id(self, language: str = "en") -> Dict[str, int]:
        """Cards per set id in the card database."""
        await self.fetch_all_sets()
        cards = await self.load_card_database(language)

        def count() -> Dict[str, int]:
            matcher, counts = self.set_matcher(), {}
            for card in cards:
                for sid in {matcher.set_id(s.set_code, s.set_name) for s in card.card_sets if s.set_code}:
                    if sid:
                        counts[sid] = counts.get(sid, 0) + 1
            return counts

        return await self._run_off_loop(count)

    async def get_set_cards(self, set_code: str, language: str = "en") -> List[ApiCard]:
        """
        Returns a list of ApiCard objects that belong to the specified set code/prefix. A set id returns only
        that set's cards; a prefix returns the cards of every set that shares it.
        Cards are sorted by highest rarity using the global RARITY_RANKING.
        """
        cards = await self.load_card_database(language)
        matching_cards = []

        matcher = None
        prefix = set_code.split('-')[0].lower()
        if catalog_sets.is_set_id(set_code):
            await self.fetch_all_sets()
            entry = self._find_set(set_code)
            if entry is None:
                return []
            matcher, prefix = self.set_matcher(), entry["code"].lower()

        for card in cards:
            if not card.card_sets:
                continue

            # Check if any set in card.card_sets matches
            belongs = False
            best_rarity_index = 999

            for cs in card.card_sets:
                cs_prefix = cs.set_code.split('-')[0].lower()
                if cs_prefix == prefix and (matcher is None or matcher.set_id(cs.set_code, cs.set_name) == set_code):
                    belongs = True
                    # Determine rarity priority
                    r = cs.set_rarity
                    try:
                        idx = RARITY_RANKING.index(r)
                    except ValueError:
                        idx = 999
                    if idx < best_rarity_index:
                        best_rarity_index = idx

            if belongs:
                # Store tuple for sorting
                matching_cards.append((card, best_rarity_index))

        # Sort by best rarity index
        matching_cards.sort(key=lambda x: x[1])

        return [x[0] for x in matching_cards]

    async def get_real_set_counts(self, language: str = "en") -> Dict[str, int]:
        """
        Returns cached unique card counts by set-code prefix.
        """
        cards = await self.load_card_database(language)
        if language not in self._set_card_counts:
            self._rebuild_card_metadata(language, cards)
        return self._set_card_counts[language]

    @audited("Correct set")
    @_catalog_mutation
    async def edit_set(self, prefix: str, name: str, data: Mapping[str, Any], language: str = "en") -> int:
        """Correct the name, the day of release or the picture of one set. Returns its printings, 0 if there is none.

        ``data`` has only what changes. ``LookupError``: the list of sets does not have this one, so nothing but its
        name, which stands in the printings, can be corrected. ``ValueError``: another set with this code has the name.
        """
        cards = await self.load_card_database(language)
        await self.fetch_all_sets()
        named = catalog_sets.name_key(name)
        coded = [s for card in cards for s in card.card_sets or [] if (s.set_code or "").split("-")[0] == prefix]
        names = {catalog_sets.name_key(s.set_name) for s in coded}
        its = [s for s in coded if catalog_sets.name_key(s.set_name) == named]
        if not its:
            return 0
        same = [entry for entry in self._all_sets if entry["code"] == prefix]
        entry = next((e for e in same if named in map(catalog_sets.name_key, [e["name"], *e["names"]])), None)
        if entry is None and len(same) == 1 and names == {named}:  # one set, which the list calls something else
            entry = same[0]
        if entry is not None and catalog_sets.name_key(entry["name"]) != named:
            data = {"name": its[0].set_name, **data}  # list and printings have one name from now on, so that they are found together
        if entry is None and set(data) - {"name"}:
            raise LookupError(name)
        if "name" in data and catalog_sets.name_key(data["name"]) != named:
            if catalog_sets.name_key(data["name"]) in names:
                raise ValueError(f"There is a set {prefix} with this name already.")
        await self._record_overlay(language, lambda doc: catalog_overlay.record_set_edit(doc, prefix, name, entry and entry["id"], data),
                                   summary=f"Corrected the set {name}")
        for printing in its if "name" in data else ():
            printing.set_name = data["name"]
        await self.save_card_database(cards, language)
        await self._run_off_loop(self._refresh_set_views)
        return len(its)

    @audited("Rename set prefix")
    @_catalog_mutation
    async def bulk_update_set_prefix(self, old_prefix: str, new_prefix: str, language: str = "en") -> int:
        """
        Updates the set prefix for all cards in the specified set.
        Preserves the suffix (region + number).
        Returns the number of variants updated.
        """
        cards = await self.load_card_database(language)
        updated_count = 0

        # Normalize prefixes for comparison
        old_p = old_prefix.strip()
        new_p = new_prefix.strip()

        if old_p == new_p or not old_p or not new_p:
            return 0

        # Sets that share a code already (from the sources) may stay together; a set never moves to another one's code.
        own = set().union(*(names for names, _ in self._sets_under(old_p, cards)))
        others = [name for names, name in self._sets_under(new_p, cards) if not names & own]

        affected = [
            card for card in cards
            if any(s.set_code.split('-')[0] == old_p for s in card.card_sets or [])
        ]
        if not affected:
            logger.info(f"Bulk updated prefix from {old_p} to {new_p}. Updated 0 variants.")
            return 0
        if others:
            raise CodeTaken(f"{new_p.upper()} is the code of {others[0]}")

        conflicts = []
        for card in affected:
            keys = {catalog_overlay._variant_key(s): s for s in card.card_sets if s.set_code.split('-')[0] != old_p}
            for s in card.card_sets:
                parts = s.set_code.split('-')
                if parts[0] != old_p:
                    continue
                parts[0] = new_p
                other = keys.get(catalog_overlay._identity_key("-".join(parts), s.set_rarity, s.image_id))
                if other is not None:
                    conflicts.append({"card_id": card.id, "name": card.name, "variant_id": s.variant_id,
                                      "set_code": s.set_code, "conflicts_with": other.variant_id,
                                      "existing_set_code": other.set_code, "set_rarity": s.set_rarity})
        if conflicts:
            raise VariantConflict(
                f"Renaming {old_p} to {new_p} would duplicate {len(conflicts)} existing printings", conflicts)

        # The rule also renames printings a later refresh brings back with the old prefix.
        await self._record_overlay(
            language, lambda doc: catalog_overlay.record_prefix_rename(doc, old_p, new_p),
            summary=f"Renamed set prefix {old_p} to {new_p}",
        )
        for card in affected:
            for s in card.card_sets:
                parts = s.set_code.split('-')
                if parts and parts[0] == old_p:
                    # Construct new code
                    parts[0] = new_p
                    s.set_code = "-".join(parts)
                    updated_count += 1

        await self.save_card_database(cards, language)
        await self._run_off_loop(self._refresh_set_views)

        logger.info(f"Bulk updated prefix from {old_p} to {new_p}. Updated {updated_count} variants.")
        return updated_count

    @audited("Add rarity to set")
    @_catalog_mutation
    async def bulk_add_rarity_to_set(self, set_prefix: str, rarity: str, language: str = "en") -> int:
        """
        Adds a new variant with the specified rarity to all cards belonging to the set.
        """
        cards = await self.load_card_database(language)
        added_count = 0
        target_prefix = set_prefix.strip()

        # Resolve rarity code
        rarity_code = None
        abbr = RARITY_ABBREVIATIONS.get(rarity)
        if abbr:
            rarity_code = f"({abbr})"
        added: List[Tuple[ApiCard, ApiCardSet]] = []

        for card in cards:
            if not card.card_sets:
                continue

            # Identify unique set codes for this prefix (handling Alt Arts / multiple codes)
            codes_in_set = {} # code -> set_name

            for s in card.card_sets:
                parts = s.set_code.split('-')
                if parts and parts[0] == target_prefix:
                    codes_in_set[s.set_code] = s.set_name

            for code, name in codes_in_set.items():
                # Check if this specific code+rarity exists
                exists = False
                for s in card.card_sets:
                    if s.set_code == code and s.set_rarity == rarity:
                        exists = True
                        break

                if not exists:
                    # Create new variant
                    new_id = str(uuid.uuid4())

                    # Try to use image_id from an existing variant of this code
                    ref_img_id = None
                    for s in card.card_sets:
                        if s.set_code == code:
                            ref_img_id = s.image_id
                            break
                    if ref_img_id is None:
                         ref_img_id = card.card_images[0].id if card.card_images else None

                    new_set = ApiCardSet(
                        variant_id=new_id,
                        set_name=name,
                        set_code=code,
                        set_rarity=rarity,
                        set_rarity_code=rarity_code,
                        set_price="0.00",
                        image_id=ref_img_id
                    )
                    added.append((card, new_set))
                    added_count += 1

        if added_count > 0:
            def record(doc):
                for card, variant in added:
                    catalog_overlay.record_variant_add(doc, card.id, variant)
            await self._record_overlay(language, record, summary=f"Added rarity {rarity} to set {target_prefix}")
            for card, variant in added:
                card.card_sets.append(variant)
            await self.save_card_database(cards, language)

        logger.info(f"Bulk added rarity {rarity} to set {target_prefix}. Added {added_count} variants.")
        return added_count

    @audited("Delete set")
    @_catalog_mutation
    async def bulk_delete_set(self, set_prefix: str, language: str = "en") -> int:
        """
        Deletes all variants belonging to the specified set prefix.
        """
        cards = await self.load_card_database(language)
        deleted_count = 0
        target_prefix = set_prefix.strip()
        if not target_prefix:
            return 0

        cards_to_remove = [
            card.id for card in cards
            if card.card_sets and all(s.set_code.split('-')[0] == target_prefix for s in card.card_sets)
        ]
        if not any(s.set_code.split('-')[0] == target_prefix for c in cards for s in c.card_sets or []):
            logger.info(f"Bulk deleted set {target_prefix}. Removed 0 variants.")
            return 0

        # A rule, so printings a later refresh brings back stay deleted.
        def record(doc):
            catalog_overlay.record_prefix_delete(doc, target_prefix)
            for cid in cards_to_remove:
                catalog_overlay.forget_local_card(doc, cid)

        await self._record_overlay(language, record, summary=f"Deleted set {target_prefix}")

        for card in cards:
            if not card.card_sets:
                continue

            original_len = len(card.card_sets)
            # Keep variants that DO NOT match the prefix
            card.card_sets = [s for s in card.card_sets if s.set_code.split('-')[0] != target_prefix]
            deleted_count += original_len - len(card.card_sets)

        if cards_to_remove:
            remove_set = set(cards_to_remove)
            new_cards = [c for c in cards if c.id not in remove_set]
            await self.save_card_database(new_cards, language)
        else:
            await self.save_card_database(cards, language)

        logger.info(f"Bulk deleted set {target_prefix}. Removed {deleted_count} variants.")
        return deleted_count

    def _create_card_from_yugipedia_data(self, card_data: Dict[str, Any], existing_cards: List[ApiCard]) -> ApiCard:
        """Helper to create an ApiCard from Yugipedia data."""
        new_id = card_data.get("database_id")
        if not new_id:
            # Generate random ID in 900xxxxxx range to avoid conflicts
            import random
            new_id = random.randint(900000000, 999999999)
            while any(c.id == new_id for c in existing_cards):
                 new_id = random.randint(900000000, 999999999)

        new_card = ApiCard(
            id=new_id,
            name=card_data.get("name", "Unknown Card"),
            type=card_data.get("type", "Normal Monster"),
            frameType="normal", # Default, ideally mapped from type
            desc=card_data.get("desc", ""),
            race=card_data.get("race", ""),
            atk=card_data.get("atk"),
            def_=card_data.get("def"),
            level=card_data.get("level"),
            linkval=card_data.get("linkval"),
            linkmarkers=card_data.get("linkmarkers"),
            attribute=card_data.get("attribute"),
            card_sets=[],
            card_images=[]
        )

        # Attempt to set frameType based on type
        t = new_card.type.lower()
        if "synchro" in t: new_card.frameType = "synchro"
        elif "fusion" in t: new_card.frameType = "fusion"
        elif "xyz" in t: new_card.frameType = "xyz"
        elif "link" in t: new_card.frameType = "link"
        elif "ritual" in t: new_card.frameType = "ritual"
        elif "token" in t: new_card.frameType = "token"
        elif "spell" in t: new_card.frameType = "spell"
        elif "trap" in t: new_card.frameType = "trap"
        elif "effect" in t: new_card.frameType = "effect"

        # Image Handling
        if card_data.get("image_url") or card_data.get("image_url_small"):
            from src.core.models import ApiCardImage
            img = ApiCardImage(
                id=new_card.id,
                image_url=card_data.get("image_url") or "",
                image_url_small=card_data.get("image_url_small") or ""
            )
            new_card.card_images.append(img)

        return new_card

    @audited("Yugipedia set import", source="import")
    @_catalog_mutation
    async def import_set_from_yugipedia(self, set_data: Dict[str, Any], language: str = "en") -> Tuple[bool, str]:
        """
        Imports a set and its cards from Yugipedia data.
        Returns (success, message).
        """
        try:
            # Ensure sets cache is loaded so we can update it
            await self.fetch_all_sets()

            cards = await self.load_card_database(language)

            set_name = set_data.get("name", "Unknown Set")
            set_code_prefix = set_data.get("code")
            cards_list = set_data.get("cards", [])

            if not cards_list:
                return False, "No cards found in set data."

            # Attempt to derive prefix if missing
            if not set_code_prefix and cards_list:
                first_code = cards_list[0].get("set_code", "")
                if '-' in first_code:
                    set_code_prefix = first_code.split('-')[0]

            updated_count = 0
            created_count = 0
            skipped_count = 0
            created_cards: List[ApiCard] = []
            added_variants: List[Tuple[int, ApiCardSet]] = []

            # Map cards by name for faster lookup
            name_map = {c.name.lower(): c for c in cards}

            # 1. Identify missing cards
            missing_cards_names = set()
            for c_data in cards_list:
                name = c_data.get("name")
                if name and name.lower() not in name_map:
                    missing_cards_names.add(name)

            # 2. Concurrently fetch missing cards
            new_cards_with_images = [] # List of ApiCards that need image download

            if missing_cards_names:
                logger.info(f"Fetching details for {len(missing_cards_names)} missing cards...")

                # Limit concurrency
                semaphore = asyncio.Semaphore(5)

                async def fetch_and_create(card_name):
                    async with semaphore:
                        data = await yugipedia_service.get_card_data_by_name(card_name)
                        if data:
                            return data
                        return None

                tasks = [fetch_and_create(name) for name in missing_cards_names]
                results = await asyncio.gather(*tasks)

                for card_data in results:
                    if card_data:
                        # Create card
                        new_card = self._create_card_from_yugipedia_data(card_data, cards)
                        cards.append(new_card)
                        created_cards.append(new_card)
                        name_map[new_card.name.lower()] = new_card
                        created_count += 1

                        if new_card.card_images:
                            new_cards_with_images.append(new_card)

                logger.info(f"Created {created_count} new cards from Yugipedia.")

            # Trigger downloads for new cards
            if new_cards_with_images:
                high_res_map = {}
                low_res_map = {}
                for c in new_cards_with_images:
                    img = c.card_images[0]
                    if img.image_url: high_res_map[c.id] = img.image_url
                    if img.image_url_small: low_res_map[c.id] = img.image_url_small

                # Fire and forget (or await if critical) - sticking to await to ensure completion before UI update if desired
                # But to avoid holding up the UI too long, we can do it in background or sequentially
                # download_batch handles existing checks
                if low_res_map:
                    asyncio.create_task(image_manager.download_batch(low_res_map, high_res=False))
                if high_res_map:
                    asyncio.create_task(image_manager.download_batch(high_res_map, high_res=True))

            # 3. Add variants
            for c_data in cards_list:
                name = c_data.get("name")
                code = c_data.get("set_code")
                rarity = c_data.get("set_rarity", "Common")

                if not name or not code:
                    continue

                target_card = name_map.get(name.lower())

                if target_card:
                    # Check if variant exists
                    exists = False
                    for s in target_card.card_sets:
                        if s.set_code == code and s.set_rarity == rarity:
                            exists = True
                            break

                    if not exists:
                        # Add Variant
                        new_var_id = str(uuid.uuid4())
                        rarity_code = None
                        abbr = RARITY_ABBREVIATIONS.get(rarity)
                        if abbr: rarity_code = f"({abbr})"

                        # Use default image id
                        img_id = target_card.card_images[0].id if target_card.card_images else None

                        new_set = ApiCardSet(
                            variant_id=new_var_id,
                            set_name=set_name,
                            set_code=code,
                            set_rarity=rarity,
                            set_rarity_code=rarity_code,
                            set_price="0.00",
                            image_id=img_id
                        )
                        target_card.card_sets.append(new_set)
                        added_variants.append((target_card.id, new_set))
                        updated_count += 1
                else:
                    skipped_count += 1

            # Update Global Sets Cache (for Browse Sets visibility)
            if set_code_prefix:
                current_entry = self._sets_cache.get(set_code_prefix)
                cache_updated = False

                if not current_entry:
                     # New Set
                     current_entry = {
                         "name": set_name,
                         "code": set_code_prefix,
                         "image": set_data.get("image_url"),
                         "date": set_data.get("date"),
                         "count": len(cards_list)
                     }
                     self._sets_cache[set_code_prefix] = current_entry
                     cache_updated = True
                elif isinstance(current_entry, dict):
                    # Update missing info
                    if not current_entry.get("date") and set_data.get("date"):
                        current_entry["date"] = set_data.get("date")
                        cache_updated = True
                    if not current_entry.get("image") and set_data.get("image_url"):
                        current_entry["image"] = set_data.get("image_url")
                        cache_updated = True
                    if not current_entry.get("name") or current_entry.get("name") == "Unknown Set":
                         current_entry["name"] = set_name
                         cache_updated = True

                if cache_updated:
                    if self._set_registry:
                        sid = current_entry.get("id")
                        if sid in self._set_registry:
                            self._set_registry[sid].update(
                                {k: current_entry.get(k) for k in ("name", "date", "image")})
                        else:
                            self._set_registry = catalog_sets.merge(self._set_registry, [current_entry])
                    try:
                        if self._set_registry:
                            await self._run_off_loop(self._refresh_set_views)
                        else:
                            await self._run_off_loop(self._save_sets_file, dict(self._sets_cache))
                    except Exception as e:
                        logger.error(f"Error saving sets file: {e}")

                if set_data.get("image_url"):
                    named = catalog_sets.name_key(set_name)
                    # Another set of this code must not get it.
                    entry = next((one for one in [current_entry, *self._all_sets] if isinstance(one, dict) and one.get("code") == set_code_prefix
                                  and named in map(catalog_sets.name_key, [one.get("name"), *(one.get("names") or [])])), None)
                    if entry:
                        listed = next((one for one in self._all_sets if one["code"] == set_code_prefix and one["name"] == entry.get("name")), entry)
                        from src.services import set_pictures  # it imports this module

                        await set_pictures.keep_imported(listed, set_data["image_url"])

            if updated_count > 0 or created_count > 0:
                def record(doc):
                    for new_card in created_cards:
                        catalog_overlay.record_custom_card(doc, new_card)
                    for cid, variant in added_variants:
                        catalog_overlay.record_variant_add(doc, cid, variant)
                await self._record_overlay(
                    language, record, summary=f"Imported set {set_name} from Yugipedia",
                )
                await self.save_card_database(cards, language)
                msg = f"Imported {updated_count} variants."
                if created_count > 0:
                    msg += f" Created {created_count} new cards."
                if skipped_count > 0:
                    msg += f" {skipped_count} cards failed to resolve."
                return True, msg
            elif skipped_count > 0:
                return False, f"No cards updated. {skipped_count} cards failed to resolve (could not fetch data)."
            else:
                return True, "No changes needed (all variants exist)."

        except Exception as e:
            logger.error(f"Set import failed: {e}", exc_info=True)
            return False, str(e)

    @audited("Yugipedia card import", source="import")
    @_catalog_mutation
    async def import_from_yugipedia(self, card_data: Dict[str, Any], selected_sets: List[Dict[str, str]], language: str = "en") -> Tuple[bool, str]:
        """
        Imports card data scraped from Yugipedia.
        Returns (success, message).
        """
        try:
            cards = await self.load_card_database(language)

            # 1. Identify Target Card
            target_card = None

            # Check ID
            if card_data.get("database_id"):
                target_card = next((c for c in cards if c.id == card_data["database_id"]), None)

            # Check Name
            if not target_card and card_data.get("name"):
                 target_card = next((c for c in cards if c.name.lower() == card_data["name"].lower()), None)

            is_new = False
            filled_fields: Dict[str, Any] = {}

            if not target_card:
                # Create New Card
                is_new = True
                target_card = self._create_card_from_yugipedia_data(card_data, cards)
                cards.append(target_card)
                logger.info(f"Created new card: {target_card.name} ({target_card.id})")

                # Download Images for new card
                if target_card.card_images:
                    img = target_card.card_images[0]
                    if img.image_url:
                        asyncio.create_task(image_manager.ensure_image(target_card.id, img.image_url, high_res=True))
                    if img.image_url_small:
                        asyncio.create_task(image_manager.ensure_image(target_card.id, img.image_url_small, high_res=False))

            else:
                # Update Existing Card
                logger.info(f"Updating existing card: {target_card.name}")
                filled_before = target_card.model_dump(mode="json", by_alias=True)
                if not target_card.desc and card_data.get("desc"): target_card.desc = card_data["desc"]
                if target_card.atk is None and card_data.get("atk") is not None: target_card.atk = card_data["atk"]
                if getattr(target_card, 'def_', None) is None and card_data.get("def") is not None:
                     target_card.def_ = card_data["def"]
                if target_card.level is None and card_data.get("level") is not None: target_card.level = card_data["level"]
                if not target_card.attribute and card_data.get("attribute"): target_card.attribute = card_data["attribute"]
                if not target_card.race and card_data.get("race"): target_card.race = card_data["race"]
                if target_card.linkval is None and card_data.get("linkval") is not None: target_card.linkval = card_data["linkval"]
                if not target_card.linkmarkers and card_data.get("linkmarkers"): target_card.linkmarkers = card_data["linkmarkers"]
                filled_after = target_card.model_dump(mode="json", by_alias=True)
                filled_fields = {
                    k: filled_after.get(k) for k in catalog_overlay.EDITABLE_CARD_FIELDS
                    if filled_before.get(k) != filled_after.get(k)
                }

            # 2. Add Selected Sets
            added_sets = 0
            added_variants: List[ApiCardSet] = []

            # Default Image ID
            image_id = target_card.card_images[0].id if target_card.card_images else None

            for s in selected_sets:
                 code = s.get("set_code")
                 rarity = s.get("set_rarity")
                 name = s.get("set_name") or await self.get_set_name_by_code(code) or "Unknown Set"

                 # Check existence
                 exists = False
                 for existing in target_card.card_sets:
                     if existing.set_code == code and existing.set_rarity == rarity:
                         exists = True
                         break

                 if not exists:
                     # Create new variant
                     new_var_id = str(uuid.uuid4())
                     rarity_code = None
                     abbr = RARITY_ABBREVIATIONS.get(rarity)
                     if abbr: rarity_code = f"({abbr})"

                     new_set = ApiCardSet(
                         variant_id=new_var_id,
                         set_name=name,
                         set_code=code,
                         set_rarity=rarity,
                         set_rarity_code=rarity_code,
                         set_price="0.00",
                         image_id=image_id
                     )
                     target_card.card_sets.append(new_set)
                     added_variants.append(new_set)
                     added_sets += 1

            def record(doc):
                if is_new:
                    catalog_overlay.record_custom_card(doc, target_card)
                elif filled_fields:
                    catalog_overlay.record_card_fields(doc, target_card.id, filled_fields)
                for variant in added_variants:
                    catalog_overlay.record_variant_add(doc, target_card.id, variant)

            await self._record_overlay(language, record, summary=f"Imported card {target_card.name} from Yugipedia")
            # Save
            await self.save_card_database(cards, language)

            msg = f"{'Created' if is_new else 'Updated'} card '{target_card.name}'."
            if added_sets > 0:
                msg += f" Added {added_sets} new variants."

            return True, msg

        except Exception as e:
            logger.error(f"Import failed: {e}", exc_info=True)
            return False, str(e)

ygo_service = YugiohService()
