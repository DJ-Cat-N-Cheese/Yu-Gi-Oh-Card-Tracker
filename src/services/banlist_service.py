"""Ban lists: the official ones (TCG, OCG, Goat, Genesys points), fetched once a week, and the owner's own.

A download never replaces a good list by a bad one. A new list is refused if it is empty, cannot be understood, is far
too short or much smaller than the newest one of its kind, or if a source that normally names a date does not. Of a
refused list with cards the owner can look at it and take it over by hand. For OCG and Genesys no source says from when
a list counts: they are saved under the day on which they were first seen, and are marked with ``date_is: seen``.

``data/catalog/ban_lists.json`` keeps what each download changed, for Undo, and the lists that were refused.
"""

import email.utils
import hashlib
import html
import json
import logging
import os
import re
import uuid
from datetime import date as Day, datetime, timedelta
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from src.core import audit_snapshots
from src.core.file_locks import lock_for
from src.core.seen import ChangedMeanwhile
from src.services import sources
from src.services.async_utils import io_bound
from src.services.sources import SourceClient, SourceError, iso, now, read_original, write_atomic, write_json
from src.services.update_scheduler import Job
from src.services.ygo_api import ygo_service

logger = logging.getLogger(__name__)

# Determine paths relative to project root, similar to other services
# Assuming running from root, or standard structure
DATA_DIR = os.path.join(os.getcwd(), "data")
BANLIST_DIR = os.path.join(DATA_DIR, "banlists")
API_URL = "https://db.ygoprodeck.com/api/v7/cardinfo.php"
GENESYS_URL = "https://www.yugioh-card.com/en/genesys/"
LIMITED_URL = "https://www.yugioh-card.com/en/limited/"

FEWEST = {"TCG": 100, "OCG": 90, "Goat": 40, "Genesys": 300}  # about half of the real lists of 2026 (215, 182, 73, 640)
WITHOUT_DATE = ("OCG", "Genesys")  # no source says from when these count
GOAT_DATE = "2005-04-01"
MUCH_SMALLER = 0.8  # of the newest list of its kind
UNKNOWN_NAMES = 0.1  # of the Genesys list; more: the card database is not complete, or the page has changed
KEEP_CHANGES = 50
LOOK_AGAIN = timedelta(days=1)  # after a list was refused

AskDate = Callable[[], Awaitable[Tuple[Optional[str], str]]]  # the date, or why there is none


class BanListRefused(RuntimeError):
    """Text for people; nothing was changed."""


class AlreadyUndone(BanListRefused):
    pass


def _is_day(value: Optional[str]) -> bool:
    try:
        return bool(value) and Day.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _today() -> str:
    return datetime.now().date().isoformat()

ANY = object()  # whatever is there is replaced


def revision_of(content: Dict[str, Any]) -> str:
    """Names exactly this content of a list."""
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()[:16]


class BanlistService:
    def __init__(self, client: Optional[SourceClient] = None):
        self.client = client or SourceClient()  # updates.py gives it the one of all updates
        self.problems: List[str] = []  # what the last fetch could not do, for people
        self.retry_at: Optional[datetime] = None
        self._ensure_directory()

    async def fetch_as_job(self, progress=lambda _: None) -> Dict[str, Optional[str]]:
        """The job of the automatic updates: the newest date of each official list."""
        from src.services.deck_rules import OFFICIAL, ban_lists

        await self.fetch_default_banlists()
        if self.problems:
            raise SourceError("", "; ".join(self.problems), self.retry_at)
        lists = await io_bound(ban_lists.all)
        return {entry.family: entry.date for entry in lists if entry.newest and not entry.own and entry.family in OFFICIAL}

    def jobs(self) -> List[Job]:
        return [Job("ban_lists", "Ban lists", "ygoprodeck", timedelta(days=7), self.fetch_as_job, also=("konami",))]

    def _ensure_directory(self):
        if not os.path.exists(BANLIST_DIR):
            try:
                os.makedirs(BANLIST_DIR)
            except OSError as e:
                logger.error(f"Failed to create banlist directory: {e}")

    # official lists ------------------------------------------------------------------

    async def fetch_default_banlists(self):
        """Downloads the TCG, OCG, Goat and Genesys lists. One that is refused does not stop the others; a site that is
        off, busy or refuses the app is not asked for the next list either."""
        self.problems, self.retry_at = [], None
        failed: Dict[str, SourceError] = {}
        for family in FEWEST:
            if ("konami" if family == "Genesys" else "ygoprodeck") in failed:
                continue
            try:
                await (self._genesys() if family == "Genesys" else self._limits(family, failed))
            except SourceError as exc:
                failed[exc.source] = exc
            except (BanListRefused, OSError) as exc:
                logger.warning("The ban list %s was not taken over: %s", family, exc)
                self._problem(f"{family}: {sources.reason(exc)}", now() + LOOK_AGAIN)
        on = self.client.settings.get()["sources"]
        for source, exc in failed.items():
            if on[source]:  # switched off is a choice, not a failure
                self._problem(str(exc), exc.retry_at or now() + timedelta(hours=6))

    def _problem(self, text: str, retry_at: datetime) -> None:
        self.problems.append(text)
        self.retry_at = max(retry_at, self.retry_at or retry_at)

    async def _limits(self, family: str, failed: Dict[str, SourceError]) -> None:
        """TCG, OCG and Goat from YGOPRODeck, which has no dates; the one of the TCG list is on Konami's page."""
        key = family.lower()
        document = await self.client.json(API_URL, {"banlist": key})
        rows = document.get("data") if isinstance(document, dict) else None
        cards: Dict[str, str] = {}
        for card in rows if isinstance(rows, list) else ():
            info = card.get("banlist_info") if isinstance(card, dict) else None
            value = info.get(f"ban_{key}") if isinstance(info, dict) else None
            if value and card.get("id"):
                cards[str(card["id"])] = str(value)
        await self.client.succeeded("ygoprodeck")

        async def date() -> Tuple[Optional[str], str]:
            if family != "TCG":
                return GOAT_DATE if family == "Goat" else None, ""
            try:
                if "konami" in failed:
                    raise failed["konami"]
                page = (await self.client.get(LIMITED_URL)).body.decode("utf-8", "replace")
                await self.client.succeeded("konami")
            except SourceError as exc:
                failed["konami"] = exc
                return None, "Konami's page, which has its date, was not read"
            days = [day for day in re.findall(r"list_(\d{4}-\d{2}-\d{2})", page) if _is_day(day)]
            return days[0] if days else None, "Konami's page has no date for it"

        await self._new_list(family, cards, date)

    async def _genesys(self) -> None:
        response = await self.client.get(GENESYS_URL)
        page = response.body.decode("utf-8", "replace")
        await self.client.succeeded("konami")
        await ygo_service.load_card_database()
        rows = re.findall(r"<tr[^>]*>\s*<td[^>]*>(.*?)</td>\s*<td[^>]*>\s*(\d+)\s*</td>", page, re.DOTALL | re.IGNORECASE)
        cards, unknown = {}, []
        for cell, points in rows:
            name = html.unescape(re.sub(r"<[^>]+>", "", cell)).replace("\u2019", "'").strip()
            card = ygo_service.search_by_name(name)
            if card:
                cards[str(card.id)] = points
            else:
                unknown.append(name)
        if unknown:
            logger.warning("Genesys: %d of %d names are not in the card database, such as %s", len(unknown), len(rows), unknown[0])
        if len(unknown) > len(rows) * UNKNOWN_NAMES:
            raise BanListRefused(f"{len(unknown)} of {len(rows)} names of the new list are not in the card database")

        async def date() -> Tuple[Optional[str], str]:
            return None, ""

        await self._new_list("Genesys", cards, date)

    async def _new_list(self, family: str, cards: Dict[str, str], date: AskDate) -> None:
        """Take a downloaded list over, or refuse it. The date is only asked for if the list is new."""
        from src.services.deck_rules import limit_of

        if not cards:
            raise BanListRefused("the new list is empty")
        odd = [value for value in cards.values() if limit_of(value) is None] if family != "Genesys" else []
        if odd:
            raise BanListRefused(f"{len(odd)} entries of the new list are not understood, such as \"{odd[0][:40]}\"")
        if not await io_bound(self._known, family, cards):
            await io_bound(self._take, family, cards, *await date())
        elif family not in WITHOUT_DATE and await io_bound(self._written_over, family):
            await io_bound(self._give_later_day, family, (await date())[0])

    def _newest(self, family: str) -> Optional[Tuple[str, Dict[str, Any]]]:
        """``(date, content)``. A damaged file is an error, so that nothing replaces it."""
        from src.services.deck_rules import split_name

        days = [date for name, date in map(split_name, self.get_banlists()) if name == family and date]
        content = read_original(self._path(f"{family}_{max(days)}")) if days else None
        return (max(days), content) if content else None

    def _known(self, family: str, cards: Dict[str, str]) -> bool:
        """The same as the newest list, or as one that was taken back: that one does not return by itself."""
        newest = self._newest(family)
        if newest and newest[1].get("cards") == cards:
            self._drop_waiting(family)
            return True
        return any(c["family"] == family and c["undone"] and c["after"]["cards"] == cards for c in self._records()["changes"])

    def _take(self, family: str, cards: Dict[str, str], date: Optional[str], no_date: str) -> None:
        newest = self._newest(family)
        before = len(newest[1].get("cards") or {}) if newest else 0
        problem = None
        if len(cards) < max(FEWEST[family], before * MUCH_SMALLER):
            problem = f"the new list has only {len(cards)} cards" + (f" instead of {before}" if before else "")
        elif not date and family not in WITHOUT_DATE:
            problem = f"there is a new list, but {no_date}"
        elif newest and date and date < newest[0]:
            problem = f"the new list is from {date}, older than the one from {newest[0]}"
        if problem is None:
            self._change(family, date, cards)
            return
        with lock_for(self.records_path):
            records = self._records()
            old = records["waiting"].get(family)
            seen = old["seen"] if old and old["cards"] == cards else iso(now())
            records["waiting"][family] = {"cards": cards, "date": date, "problem": problem, "seen": seen}
            self._save_records(records)
        raise BanListRefused(problem)

    def _written_over(self, family: str) -> List[Dict[str, Any]]:
        """The changes that put the newest list in the place of another one of the same day, the last one first."""
        newest = self._newest(family)
        found: List[Dict[str, Any]] = []
        there = newest[1] if newest else None
        for change in reversed(self._records()["changes"]):
            if (there and change["family"] == family and not change["undone"] and change["before"] and change["after"] == there
                    and change["before"].get("cards") != there["cards"]):
                found.append(change)
                there = change["before"]
        return found

    def _give_later_day(self, family: str, date: Optional[str]) -> None:
        """The cards were new before their day was on Konami's page, so they stand under the day of the list before
        them. Now that it is there, both lists get their own file."""
        with lock_for(self.records_path):
            early = self._written_over(family)
            if early and date and date > early[0]["after"]["date"]:
                self._change(family, date, early[0]["after"]["cards"], early[-1]["before"].get("cards") or {})
                for change in early:
                    self.undo(change["id"])

    # what changed, and the way back ----------------------------------------------------

    @property
    def records_path(self) -> str:
        # Not in data/sources/, which may be deleted and is not in a backup.
        return os.path.join(os.path.dirname(self.client.store.directory), "catalog", "ban_lists.json")

    def _records(self) -> Dict[str, Any]:
        stored = read_original(self.records_path) or {}
        return {"changes": stored.get("changes") or [], "waiting": stored.get("waiting") or {}}

    def _save_records(self, records: Dict[str, Any]) -> None:
        write_json(self.records_path, records, compact=True)  # in this order, so that a file goes back byte for byte

    def _drop_waiting(self, family: str) -> None:
        with lock_for(self.records_path):
            records = self._records()
            if records["waiting"].pop(family, None):
                self._save_records(records)

    def _path(self, name: str) -> str:
        return os.path.join(BANLIST_DIR, f"{name}.json")

    def _there(self, name: str) -> Optional[Dict[str, Any]]:
        return read_original(self._path(name))

    def _content(self, family: str, date: Optional[str], cards: Dict[str, str], kind: Optional[str] = None,
                 max_points: int = 100) -> Dict[str, Any]:
        kind = kind or ("genesys" if "genesys" in family.lower() else "classical")
        return {"name": family, "type": kind, "cards": cards, **({"max_points": max_points} if kind == "genesys" else {}),
                **({"date": date} if date else {})}

    def _change(self, family: str, date: Optional[str], cards: Dict[str, str], previous: Optional[Dict[str, str]] = None) -> str:
        """Save an official list; without a date under today's, marked. How it was before is noted first, so there is a
        way back whatever happens then."""
        name = f"{family}_{date or _today()}"
        with lock_for(self.records_path), lock_for(self._path(name)):
            records, newest, before = self._records(), self._newest(family), self._there(name)
            content = self._content(family, date or _today(), cards)
            if not date:
                content["date_is"] = "seen"
            if newest and "max_points" in newest[1]:
                content["max_points"] = newest[1]["max_points"]
            change = {"id": f"bl-{uuid.uuid4().hex}", "at": iso(now()), "family": family, "file": name, "before": before, "after": content,
                      "previous": previous or (newest[1].get("cards") or {} if newest else None), "undone": None}
            last = next((c for c in reversed(records["changes"]) if c["file"] == name and not c["undone"]), None)
            never_written = last["id"] if last and last["before"] == before else None  # OpenYuGi was stopped before that
            records["changes"] = [*(c for c in records["changes"] if c["id"] != never_written), change][-KEEP_CHANGES:]
            self._save_records(records)
            self._write_json(self._path(name), content)
            if records["waiting"].pop(family, None):
                self._save_records(records)
        return change["id"]

    def changes(self) -> List[Dict[str, Any]]:
        """Newest first, without one that was noted but never written."""
        found = []
        for change in reversed(self._records()["changes"]):
            try:
                written = change["undone"] or self._there(change["file"]) != change["before"]
            except OSError:  # damaged since; the undo says so
                written = True
            if written:
                found.append({**{name: change[name] for name in ("id", "at", "family", "undone")}, "date": change["after"]["date"],
                              "is_seen": change["after"].get("date_is") == "seen", "cards": len(change["after"]["cards"]),
                              "is_first": change["previous"] is None, **self._counts(change["previous"], change["after"]["cards"])})
        return found

    def waiting(self) -> List[Dict[str, Any]]:
        """Lists that were refused and that the owner can take over."""
        found = []
        for family, one in sorted(self._records()["waiting"].items()):
            newest = self._newest(family)
            old = newest[1].get("cards") or {} if newest else None
            needs_date = family not in WITHOUT_DATE and not (one["date"] and (newest is None or one["date"] >= newest[0]))
            found.append({**{name: one[name] for name in ("seen", "date", "problem")}, "id": f"wait-{family}", "family": family,
                          "needs_date": needs_date, "newest": newest[0] if newest else None, "cards": len(one["cards"]),
                          "cards_before": None if old is None else len(old), **self._counts(old, one["cards"])})
        return found

    @staticmethod
    def _lines(old: Optional[Dict[str, str]], new: Dict[str, str]) -> List[Dict[str, Any]]:
        old = old or {}
        return [{"card_id": int(card) if card.isdigit() else 0, "before": old.get(card), "after": new.get(card)}
                for card in {**old, **new} if old.get(card) != new.get(card)]

    def _counts(self, old: Optional[Dict[str, str]], new: Dict[str, str]) -> Dict[str, int]:
        lines = self._lines(old, new)
        added, removed = sum(line["before"] is None for line in lines), sum(line["after"] is None for line in lines)
        return {"added": added, "removed": removed, "changed": len(lines) - added - removed}

    def detail(self, list_id: str) -> List[Dict[str, Any]]:
        """Every card whose limit or points differ from the list before. ``list_id``: of a change or of a refused list."""
        records = self._records()
        change = next((c for c in records["changes"] if c["id"] == list_id), None)
        if change:
            return self._lines(change["previous"], change["after"]["cards"])
        family = list_id.removeprefix("wait-")
        if family not in records["waiting"]:
            raise LookupError("This ban list is not known any more")
        newest = self._newest(family)
        return self._lines(newest[1].get("cards") if newest else None, records["waiting"][family]["cards"])

    def take_over(self, list_id: str, date: Optional[str] = None) -> str:
        """The owner wants a list that was refused, or one that was taken back. Returns the id for :meth:`undo`."""
        with lock_for(self.records_path):
            records = self._records()
            change = next((c for c in records["changes"] if c["id"] == list_id and c["undone"]), None)
            if change:
                after = change["after"]
                family, one = change["family"], {"cards": after["cards"], "date": None if after.get("date_is") == "seen" else after["date"]}
                now_used = self._newest(family)
                if now_used and now_used[1].get("cards") == one["cards"]:
                    raise BanListRefused("This list is in use already")
            else:
                family = list_id.removeprefix("wait-")
                one = records["waiting"].get(family)
            if one is None:
                raise LookupError("This ban list is not known any more")
            day = date or one["date"]
            if day and not _is_day(day) or not day and family not in WITHOUT_DATE:
                raise BanListRefused("Say from when the list counts")
            newest = self._newest(family)
            if newest and (day or _today()) < newest[0]:  # it would be saved, and nobody would ever use it
                raise BanListRefused(f"The list from {newest[0]} would still be the one that is used. Choose that day or a later one")
            return self._change(family, day, one["cards"])

    def undo(self, change_id: str) -> None:
        with lock_for(self.records_path):
            records = self._records()
            change = next((c for c in records["changes"] if c["id"] == change_id), None)
            if change is None:
                raise LookupError("This change is not known any more")
            if change["undone"]:
                raise AlreadyUndone("This ban list is already as before")
            with lock_for(self._path(change["file"])):
                there = self._there(change["file"])
                if there != change["before"]:  # else an undo that was interrupted
                    if there != change["after"]:
                        raise BanListRefused("The list was changed since, so it stays")
                    self._write_json(self._path(change["file"]), change["before"], "Undone:")
                change["undone"] = iso(now())
                self._save_records(records)

    async def save_banlist(self, name: str, data: Dict[str, str], date: Optional[str] = None, banlist_type: Optional[str] = None, max_points: int = 100,
                           expected: Any = ANY):
        """
        Saves a banlist (id -> status map) to a JSON file.
        If date is provided, appends it to the filename and includes it in JSON.
        ``expected``: ``revision_of`` the list that is replaced, ``None`` for a new one. ``ChangedMeanwhile`` if it is another by now.
        """
        self._ensure_directory()
        content = self._content(name, date, data, banlist_type, max_points)
        await io_bound(self._write_json, self._path(f"{name}_{date}" if date else name), content, None, expected)

    def _write_json(self, filepath, content, did: Optional[str] = None, expected: Any = ANY):
        """``content`` None: remove the file."""
        with lock_for(filepath):
            before = audit_snapshots.read_json_document(filepath)
            if expected is not ANY and expected != (None if before is None else revision_of(before)):
                raise ChangedMeanwhile()
            if content is None:
                os.remove(filepath)
            else:
                write_atomic(filepath, json.dumps(content, indent=2).encode("utf-8"))
            name = os.path.splitext(os.path.basename(filepath))[0]
            audit_snapshots.record_document_change(
                "banlist", name, before, content, depth=2,
                summary=f"{did or ('Saved' if before is not None else 'Created')} banlist {name}",
            )

    async def load_banlist(self, name: str) -> Dict:
        """
        Loads the full banlist content (including metadata) from JSON.
        'name' can be the full filename (minus extension) or just the prefix.
        Returns a Dict which always contains "cards".
        """
        filepath = os.path.join(BANLIST_DIR, f"{name}.json")
        if not os.path.exists(filepath):
            return {"cards": {}}

        try:
            content = await io_bound(self._read_json, filepath)
            if "cards" not in content:
                content["cards"] = {}
            return content
        except Exception as e:
            logger.error(f"Error loading banlist {name}: {e}")
            return {"cards": {}}

    def _read_json(self, filepath):
        with open(filepath, 'r', encoding='utf-8') as f:
            return json.load(f)

    def get_banlists(self) -> List[str]:
        """Returns a list of available banlist names (filenames without extension)."""
        if not os.path.exists(BANLIST_DIR): return []
        files = [f.replace('.json', '') for f in os.listdir(BANLIST_DIR) if f.endswith('.json')]
        # Sort by Name then Date (descending date usually better? or just alphabetical?)
        # Alphabetical puts Genesys_2024... together.
        return sorted(files, reverse=True) # Reverse ensures newest dates usually come first if format is YYYY-MM-DD

banlist_service = BanlistService()
