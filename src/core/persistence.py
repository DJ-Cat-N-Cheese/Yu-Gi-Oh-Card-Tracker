import base64
import contextlib
import functools
import hashlib
import json
import yaml
import os
import re
import tempfile
import threading
import time
import uuid
import logging
import unicodedata
from urllib.parse import unquote
from contextlib import ExitStack, contextmanager
from dataclasses import asdict
from datetime import datetime, timezone
from pydantic import AfterValidator
from pydantic_core import to_json
from typing import Annotated, Any, Callable, ContextManager, Dict, Iterable, Iterator, List, Mapping, Optional, Tuple, Union
from src.core.models import Collection, Deck
from src.core.actor_context import Actor, acting_as, get_current_actor
from src.core.audit import audit, new_correlation_id
from src.core import audit_snapshots, collection_change, live, stack_origin, ydk
from src.core.collection_change import SavedChange
from src.core import user_scope
from src.core.file_locks import deck_files_under, lock_for, locks_for
from src.core.process_lock import LockTimeout, lock_if_possible
from src.core.save_merge import SaveConflictError, merge_collection_snapshots, merge_deck_sections  # noqa: F401

DATA_DIR = "data"
COLLECTIONS_DIR = os.path.join(DATA_DIR, "collections")
DECKS_DIR = os.path.join(DATA_DIR, "decks")
MAX_DECK_FOLDER_DEPTH = 5
MAX_NAME_BYTES = 255
# Exact copies of deleted decks, below the decks folder; hidden, so no list shows it.
DELETED_DECKS_DIR = ".deleted"
logger = logging.getLogger(__name__)


def _validate_no_traversal(raw_value: str, *, allow_slash: bool, label: str) -> None:
    """Validate raw, URL-decoded, and NFKC-normalized forms against traversal tokens."""
    candidates = {raw_value}
    decoded = raw_value
    for _ in range(3):
        decoded = unquote(decoded)
        candidates.add(decoded)
    for candidate in list(candidates):
        candidates.add(unicodedata.normalize('NFKC', candidate))

    forbidden = ('\\', '..') if allow_slash else ('/', '\\', '..')
    for candidate in candidates:
        if '\0' in candidate:
            raise ValueError(f'{label} cannot contain null bytes')
        if ':' in candidate:
            raise ValueError(f'{label} cannot contain drive or colon characters')
        if any(token in candidate for token in forbidden):
            raise ValueError(f"{label} cannot include path separators or '..'")


def _deck_names_locked(method: Callable[..., Any]) -> Callable[..., Any]:
    """Hold the lock of the decks folder for a whole change, so that a name that was free when it
    was looked up is still free when it is used. Taken before the locks of single files."""
    @functools.wraps(method)
    def locked(self, *args, **kwargs):
        with lock_for(self.decks_dir):
            return method(self, *args, **kwargs)
    return locked


def _deck_names_locked_if_new(method: Callable[..., Any]) -> Callable[..., Any]:
    """The same for a save: only a deck that is not there yet takes a name."""
    @functools.wraps(method)
    def locked(self, content, filename, group='main', **options):
        known = self._deck_in(self.normalize_deck_group(group), str(filename or ''))
        with contextlib.nullcontext() if known and not options.get("create") else lock_for(self.decks_dir):
            return method(self, content, filename, group, **options)
    return locked


_RENAMES = ".renames"  # below the collections: a note for each rename that is under way
_RENAMING = ".renaming"  # after the file name: a collection on its way to another name


def same_name(name: str) -> str:
    """Two names are the same if they differ only in case or in how accents are stored, as for the file systems of
    macOS and Windows: ``Straße`` and ``STRASSE`` are one file there."""
    return unicodedata.normalize('NFC', unicodedata.normalize('NFC', name).casefold())


def _names_like(directory: str, name: str) -> List[str]:
    try:
        return [other for other in os.listdir(directory) if same_name(other) == same_name(name)]
    except OSError:
        return []


def _name_on_disk(directory: str, wanted: str) -> Optional[str]:
    """The entry of ``directory`` that ``wanted`` means: this very name, or the only one like it."""
    like = _names_like(directory, wanted)
    return wanted if wanted in like else like[0] if len(like) == 1 else None


def _check_length(name: str) -> None:
    """Files and folders can have 255 bytes in their names nearly everywhere; one letter can be up to four."""
    try:
        length = len(name.encode("utf-8"))
    except UnicodeEncodeError:
        raise ValueError("The name has characters that cannot be stored") from None
    if length > MAX_NAME_BYTES:
        raise ValueError("The name is too long")


def _numbered(stem: str, addition: str) -> str:
    """``stem`` and an addition such as `` (2)`` as a file name, the stem shortened if need be."""
    room = MAX_NAME_BYTES - len(f"{addition}.ydk")
    return stem.encode("utf-8")[:room].decode("utf-8", "ignore") + f"{addition}.ydk"


def _new_folder_name(name: str) -> str:
    clean = unicodedata.normalize('NFC', name.strip())
    if not clean or not all(c.isalnum() or c in " -_" or unicodedata.category(c).startswith('M') for c in clean):
        raise ValueError(f"Invalid deck group name '{name.strip()}': only letters, digits, spaces, - and _ are allowed")
    _check_length(clean)
    return clean


def sanitize_collection_filename(filename: str) -> str:
    """Validate and return a collection filename without path components."""
    raw_filename = str(filename or '').strip()

    # Check the raw name plus URL-decoded and Unicode-normalized forms so
    # encoded traversal sequences (%2e%2e%2f, %252e...) and lookalike
    # characters (fullwidth dots/slashes) cannot smuggle path components
    # past the literal checks below.
    candidates = {raw_filename}
    decoded = raw_filename
    for _ in range(3):
        decoded = unquote(decoded)
        candidates.add(decoded)
    for candidate in list(candidates):
        candidates.add(unicodedata.normalize('NFKC', candidate))

    for candidate in candidates:
        if '\0' in candidate:
            raise ValueError('Collection name cannot contain null bytes')
        if any(token in candidate for token in ('/', '\\', '..')):
            raise ValueError("Collection name cannot include path separators or '..'")

    clean_filename = os.path.basename(raw_filename)
    if not clean_filename or clean_filename in {'.', '..'}:
        raise ValueError('Invalid collection name')
    if clean_filename != raw_filename:
        raise ValueError('Collection name cannot include path components')

    return clean_filename


_NOT_ON_WINDOWS = re.compile(r'[<>:"|?*\x00-\x1f\x7f]')
_DEVICES = re.compile(r'(con|prn|aux|nul|conin\$|conout\$|(com|lpt)[0-9\u00b9\u00b2\u00b3])\s*(\..*)?', re.IGNORECASE)
MAX_COLLECTION_NAME_BYTES = 200


def check_new_name(filename: str) -> None:
    """A new name of a collection or deck has to work on every system, or a backup could not be unpacked on another
    computer. For names that are given now; a file that is there already keeps its name. ``ValueError`` says what is wrong."""
    stem = os.path.splitext(filename)[0]
    if stem != stem.strip() or stem.startswith('.') or stem.endswith('.'):
        raise ValueError("The name cannot begin or end with a dot or a space")
    if _NOT_ON_WINDOWS.search(stem):
        raise ValueError('The name cannot have any of < > : " | ? * or a line break')
    if _DEVICES.fullmatch(stem):
        raise ValueError(f"Windows keeps the name {stem} for itself")


def check_new_collection_name(filename: str) -> None:
    """:func:`check_new_name`, and not too long."""
    check_new_name(filename)
    stem = os.path.splitext(filename)[0]
    try:
        too_long = len(stem.encode("utf-8")) > MAX_COLLECTION_NAME_BYTES
    except UnicodeEncodeError:
        raise ValueError("The name has characters that cannot be stored") from None
    if too_long:
        raise ValueError("The name is too long")


def move_to_new(source: str, target: str) -> None:
    """Put ``source`` where nothing is yet. ``FileExistsError`` if there is something: the file system itself decides
    whether two names are the same, so no other file is ever replaced."""
    try:
        os.link(source, target)
    except FileExistsError:
        raise
    except OSError:  # a file system without hard links: hold the name first
        with open(target, "x"):
            pass
        try:
            os.replace(source, target)
        except OSError:
            os.remove(target)
            raise
    else:
        os.remove(source)


def _rename_in_place(old: str, new: str) -> None:
    """Give a file a name that differs only in case or accents. It is in the folder under one of the two all the time:
    a page that finds neither takes the collection for deleted and opens another one."""
    os.rename(old, new)
    if os.path.basename(new) in os.listdir(os.path.dirname(new) or "."):
        return
    # A folder of macOS or Windows inside a Linux container: both names are one file, so nothing was done.
    between = old + _RENAMING
    os.rename(old, between)
    try:
        os.rename(between, new)
    except OSError:
        os.rename(between, old)
        raise


def revision_of(content: bytes) -> str:
    """Names the state of a file. Everywhere else it is just text that is equal or not."""
    return hashlib.sha256(content).hexdigest()[:20]


# For request models: a wrong name is a wrong request, not a server error.
CollectionFile = Annotated[str, AfterValidator(sanitize_collection_filename)]


class RevisionError(ValueError):
    """The file is no longer at the revision the caller last saw; nothing was written."""

    def __init__(self, filename: str, current: Optional[str]):
        super().__init__(f"{filename} was changed since you loaded it. Reload it and try again.")
        self.current = current


class WrongCollectionFileError(ValueError):
    """A collection loaded from one file was about to be written over another."""

    def __init__(self, source: str, target: str):
        self.source, self.target = source, target
        super().__init__(f"Not saved: this collection was loaded from {source}, not from {target}")


BUSY_SECONDS = 3.0  # pages, API and agents wait for another process no longer than this


class CollectionBusyError(LockTimeout):
    """Another process is changing the collection. Nothing was saved."""

    def __init__(self, filename: str):
        super().__init__(f"{filename} is being changed by another OpenYuGi process, so nothing was saved. Try again in a moment.")


_held: Dict[str, Tuple[int, int]] = {}  # lock file: (thread, how often it entered)
_afterwards = threading.local()  # what waits until this thread holds no collection file any more


def _once_free(work: Callable[[], None]) -> None:
    _afterwards.work = [*getattr(_afterwards, "work", ()), work]


def _is_free() -> None:
    """Whoever follows a change may need a lock that comes before those of collections, see ``file_locks.py``."""
    if any(thread == threading.get_ident() for thread, _ in list(_held.values())):
        return
    work, _afterwards.work = getattr(_afterwards, "work", ()), []
    for one in work:
        one()


def storages_renamed(before: Iterable[str], after: Iterable[str]) -> Dict[str, Optional[str]]:
    """What became of the storages in one change: old name -> new name, or None if it was deleted. A renamed one keeps its
    place among the others, also with Undo."""
    old, new = list(before), list(after)
    gone, made = [name for name in old if name not in new], [name for name in new if name not in old]
    if len(gone) == len(made) == 1 and old.index(gone[0]) == new.index(made[0]):
        return {gone[0]: made[0]}
    return dict.fromkeys(gone)


locks_before_moving: List[Callable[[], ContextManager[Any]]] = []  # of what has to follow a new name or a merge at once


@contextmanager
def moving_files(*filepaths: str) -> Iterator[None]:
    """``exclusive_files`` for a rename, a merge or its Undo. Whoever follows it by changing something that has a lock
    before those of collections (see ``file_locks.py``) has it already."""
    with ExitStack() as held:
        for lock in locks_before_moving:
            held.enter_context(lock())
        with exclusive_files(*filepaths):
            yield


@contextmanager
def exclusive_files(*filepaths: str) -> Iterator[None]:
    """Keep every other thread and OpenYuGi process from changing these collection files. Re-entrant.

    Files are locked in one global order. A file system without locks only keeps the threads apart, as before."""
    deadline = time.monotonic() + BUSY_SECONDS  # one time for all: who queued behind a waiting thread does not start anew
    lock_files = {os.path.join(os.path.dirname(os.path.abspath(p)), ".locks", same_name(os.path.basename(p)) + ".lock"): p
                  for p in filepaths}
    try:
        with locks_for(filepaths), ExitStack() as held:
            for lock_file in sorted(lock_files):
                held.enter_context(_process_lock(lock_file, os.path.basename(lock_files[lock_file]), deadline))
            yield
    finally:
        _is_free()


@contextmanager
def _process_lock(lock_file: str, filename: str, deadline: float) -> Iterator[None]:
    me = threading.get_ident()
    thread, depth = _held.get(lock_file, (me, 0))
    if depth and thread == me:
        _held[lock_file] = (me, depth + 1)
        try:
            yield
        finally:
            _held[lock_file] = (me, depth)
        return
    lock: Any = lock_if_possible(lock_file, max(0.05, deadline - time.monotonic()))
    try:
        lock.__enter__()
    except LockTimeout:
        raise CollectionBusyError(filename) from None
    _held[lock_file] = (me, 1)
    try:
        yield
    finally:
        _held.pop(lock_file, None)
        lock.__exit__(None, None, None)


_HALF = re.compile(r"\\u[dD][89a-fA-F]")  # any half; two that belong together are put together by json


def _whole(value: Any) -> Any:
    """Half an emoji becomes the sign for an unreadable character, everything else stays."""
    if isinstance(value, str):
        return value.encode("utf-16", "surrogatepass").decode("utf-16", "replace")
    if isinstance(value, dict):
        return {_whole(key): _whole(item) for key, item in value.items()}
    return [_whole(item) for item in value] if isinstance(value, list) else value


def _json_text(data: Any) -> str:
    """The layout of ``json.dumps``, but more than ten times faster."""
    try:
        return to_json(data, indent=2, ensure_ascii=True).decode('ascii')
    except ValueError:  # a text holds half an emoji, which only json writes; the collection must stay savable
        return json.dumps(data, indent=2)


def collection_order(filename: str) -> Tuple[str, str]:
    """Collections by name. ``byName`` in ``web/src/data/whichOpen.ts`` sorts in the same way."""
    return os.path.splitext(filename)[0].lower(), filename


def collections_in(folder: str) -> List[str]:
    """In the same order everywhere: the first one can be opened by itself."""
    if not os.path.exists(folder):
        return []
    return sorted((name for name in os.listdir(folder) if name.endswith((".json", ".yaml", ".yml"))), key=collection_order)


class PersistenceManager:
    def __init__(
        self,
        data_dir: str = COLLECTIONS_DIR,
        decks_dir: str = DECKS_DIR,
        *,
        create_dirs: Optional[bool] = None,
    ):
        self.data_dir = data_dir
        self.decks_dir = decks_dir
        if create_dirs is None:
            create_dirs = (data_dir != COLLECTIONS_DIR or decks_dir != DECKS_DIR)
        if create_dirs:
            os.makedirs(self.data_dir, exist_ok=True)
            os.makedirs(self.decks_dir, exist_ok=True)
        # Last known on-disk state of each collection file, keyed by absolute
        # path and validated by (mtime_ns, size), so a save can audit what
        # changed without re-reading the old file.
        self._collection_snapshots: dict = {}
        self.rename_listeners: list = []  # called with (old, new) file name
        self.delete_listeners: list = []  # called with the file name and the history group of the deletion
        self.storage_listeners: list = []  # called with (file name, {old name of a storage: new name, or None if deleted}), once no file is held
        self.merge_listeners: list = []  # called with (merged file, {file it was made of: {storage: its name in the merged one}}, whether that was undone)
        self.back_listeners: list = []  # a deleted one was brought back: (its name then, its name now, history group of the deletion)

    @property
    def ui_state_path(self) -> str:
        """Beside the collections; the taken-over account's in ``DATA_DIR`` as before (multi-user)."""
        if self.data_dir == COLLECTIONS_DIR:
            return os.path.join(DATA_DIR, "ui_state.json")
        return os.path.join(os.path.dirname(os.path.normpath(self.data_dir)) or ".", "ui_state.json")

    @staticmethod
    def _path_key(path: str) -> str:
        return os.path.normcase(os.path.abspath(path))

    @staticmethod
    def _stat_key(path: str) -> Optional[Tuple[int, int]]:
        try:
            st = os.stat(path)
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size)

    def _remember_collection_snapshot(self, filepath: str, snapshot: Optional[dict]) -> None:
        key = os.path.abspath(filepath)
        stat_key = self._stat_key(filepath)
        if snapshot is None or stat_key is None:
            self._collection_snapshots.pop(key, None)
        else:
            self._collection_snapshots[key] = (stat_key, snapshot)

    def _collection_snapshot_on_disk(self, filename: str, filepath: str) -> Optional[dict]:
        """Snapshot of the collection as currently stored (None if no file)."""
        stat_key = self._stat_key(filepath)
        if stat_key is None:
            return None
        cached = self._collection_snapshots.get(os.path.abspath(filepath))
        if cached and cached[0] == stat_key:
            return cached[1]
        try:
            return audit_snapshots.collection_snapshot(self._read_collection_file(filename, filepath))
        except Exception as exc:
            logger.warning(f"Could not read previous state of {filename} for the audit log: {exc}")
            return {"meta": {}, "entries": {}, "storage": {}}

    def list_collections(self) -> List[str]:
        """The file names of the collections, by name."""
        return collections_in(self.data_dir)

    def load_collection(self, filename: str) -> Collection:
        """Loads a collection from a JSON or YAML file."""
        filename = sanitize_collection_filename(filename)
        logger.info(f"Loading collection: {filename}")
        filepath = os.path.join(self.data_dir, filename)
        if not os.path.exists(filepath):
            logger.error(f"Collection file {filename} not found.")
            raise FileNotFoundError(f"Collection file {filename} not found.")

        try:
            collection = self._read_collection_file(filename, filepath)
        except Exception as e:
            logger.error(f"Error loading collection {filename}: {e}")
            raise
        collection._base_path = self._path_key(filepath)
        stack_origin.remember(collection)
        try:
            snapshot = audit_snapshots.collection_snapshot(collection)
            self._remember_collection_snapshot(filepath, snapshot)
            collection._base_snapshot = snapshot
        except Exception as exc:  # pragma: no cover - auditing must never block loading
            logger.warning(f"Could not snapshot collection {filename}: {exc}")
        return collection

    @staticmethod
    def _read_collection_file(filename: str, filepath: str) -> Collection:
        with open(filepath, 'r', encoding='utf-8') as f:
            if filename.endswith('.json'):
                text = f.read()
                data = json.loads(text)
                if _HALF.search(text):  # older versions stored half an emoji, which no answer and no fast writer takes
                    data = _whole(data)
            elif filename.endswith(('.yaml', '.yml')):
                data = yaml.safe_load(f)
            else:
                raise ValueError("Unsupported file format")
        return Collection(**data)

    def _atomic_write_text(self, filepath: str, writer: Callable[[Any], None],
                           before_replace: Optional[Callable[[str], None]] = None, *, new: bool = False) -> None:
        """Atomically writes UTF-8 text via a temp file and cleans up on failure.

        ``new``: the file must not be there yet, also not under a name that this file system takes for the same;
        else ``FileExistsError``.

        ``before_replace(temp file)`` runs when the new content is complete on disk but not yet
        in place; if it raises, the old file stays.
        """
        abs_path = os.path.abspath(filepath)
        directory = os.path.dirname(abs_path)
        os.makedirs(directory, exist_ok=True)
        fd, temp_filepath = tempfile.mkstemp(prefix=".openyugi-", suffix=".tmp", dir=directory)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                writer(f)
                f.flush()
                os.fsync(f.fileno())
            if before_replace is not None:
                before_replace(temp_filepath)

            # Retry logic for Windows file locking issues
            max_retries = 3
            for attempt in range(max_retries):
                try:
                    (move_to_new if new else os.replace)(temp_filepath, abs_path)
                    break
                except PermissionError:
                    if attempt < max_retries - 1:
                        time.sleep(0.1)
                    else:
                        raise
        except Exception:
            if os.path.exists(temp_filepath):
                try:
                    os.remove(temp_filepath)
                except OSError as cleanup_err:
                    logger.warning(f"Failed to remove temporary file {temp_filepath}: {cleanup_err}")
            raise

    def save_collection(self, collection: Collection, filename: str, *, force: bool = False,
                        confirmed: Optional[SaveConflictError] = None, save_as: bool = False,
                        before_replace: Optional[Callable[[str], None]] = None, new: bool = False) -> SavedChange:
        """Saves a collection to a file.

        A collection belongs to the file it was loaded from or last saved to.
        Saving it to any other file raises :class:`WrongCollectionFileError`
        (nothing is written, also with ``force``), so a page that mixes up two
        collections can never write one over the other. To write it elsewhere on
        purpose, pass ``save_as=True`` (the collection then belongs to the new
        file) or use :meth:`create_collection`, which refuses an existing file.
        A collection built in memory belongs to no file and is written as given.

        If the file changed since ``collection`` was loaded (or last saved), the
        other changes are merged into it instead of being overwritten, and
        ``collection`` is updated in place to the merged state. Changes that
        cannot be combined raise :class:`SaveConflictError` and nothing is
        written; ``force=True`` takes every conflicting card or field from
        ``collection`` (after the user confirmed). Pass the conflict the user
        answered as ``confirmed``: if the file changed again since, the answer
        was about another state and new conflicts are raised again.

        Returns the content of the file before and after this save; a changelog
        entry must be built from these (``undo_service.save_and_log``), because
        a merge can do less or more than the caller's own edits. If writing
        fails, ``collection`` is unchanged and the save can simply be repeated.

        ``before_replace(temp file)`` is called once everything is checked and written, right
        before the new file takes its place (``services/operations.py``: a change of several
        stores is decided there). If it raises, nothing is saved.
        """
        filename = sanitize_collection_filename(filename)
        if not filename.endswith(('.json', '.yaml', '.yml')):
            raise ValueError("Unsupported file format")

        logger.info(f"Saving collection: {filename}")
        filepath = os.path.join(self.data_dir, filename)

        # One writer per file from "before" to the history entry, so the
        # recorded change is exactly what this write did to the file on disk.
        with exclusive_files(filepath):
            same_file = collection._base_path == self._path_key(filepath)
            if collection._base_path is not None and not same_file and not save_as:
                error = WrongCollectionFileError(os.path.basename(collection._base_path), filename)
                logger.error(str(error))
                raise error
            before, new_file = self._collection_snapshot_on_disk(filename, filepath), not os.path.exists(filepath)
            previous_revision = self.collection_revision(filename)
            # Only a copy loaded from this very file can be stale; a copy saved
            # under another name (save as) is written as given.
            base = collection._base_snapshot if same_file else None
            if force and confirmed is not None and before != confirmed.theirs:
                force = False
            if base is not None and before is None:
                if not force:
                    raise SaveConflictError(f"Collection {filename}", [], gone=True)
            saving = collection
            if base is not None and before is not None and before is not base and before != base:
                saving = self._merged_copy(collection, base, before, filename, prefer_mine=force)
            data = saving.model_dump(mode='json')
            # Taken with the data, not after the write: an edit made while the file
            # is written must not count as saved.
            after = audit_snapshots.collection_snapshot(saving)

            def _write(f):
                if filename.endswith('.json'):
                    f.write(_json_text(data))
                else:
                    yaml.safe_dump(data, f)

            try:
                self._atomic_write_text(filepath, _write, *([before_replace] if before_replace else []), **({"new": True} if new else {}))
            except Exception as e:
                logger.error(f"Error saving collection {filename}: {e}")
                raise
            handed_over = collection
            if saving is not collection:  # only now: a failed write must not leave a merged copy behind
                handed_over = collection.model_copy()
                for name in type(collection).model_fields:
                    setattr(collection, name, getattr(saving, name))
            self._remember_collection_snapshot(filepath, after)
            if new_file:
                self._changelog(filename, "follow_new_file", after["entries"])
            collection._base_snapshot = after
            collection._base_path = self._path_key(filepath)
            recorded = audit_snapshots.record_collection_change(filename, before, after)
            saved = SavedChange(before, after, previous_revision, self.collection_revision(filename),
                                recorded[0]["correlation_id"] if recorded else None)
            self._tell_scans("collection_changed", filename, handed_over, base, saved)
            stack_origin.remember(collection)
            if saved.revision != previous_revision:
                live.publish(f"collection:{filename}", "changed", collection_change.summary(filename, saved))
            if renamed := storages_renamed((before or {}).get("storage", ()), after["storage"]):
                self.tell_storages(filename, renamed)
            return saved

    def tell_storages(self, filename: str, renamed: Dict[str, Optional[str]]) -> None:
        with exclusive_files(os.path.join(self.data_dir, filename)):
            _once_free(lambda: self._tell(self.storage_listeners, filename, renamed))

    def set_base(self, collection: Collection, filename: str, snapshot: Dict[str, Any]) -> None:
        """Declare which state of ``filename`` ``collection`` was derived from.

        For a collection rebuilt from memory (undo of an import): its save then
        writes only the difference to ``snapshot`` and keeps other changes.
        """
        collection._base_path = self._path_key(os.path.join(self.data_dir, filename))
        collection._base_snapshot = snapshot

    def create_collection(self, collection: Collection, filename: str) -> None:
        """Write a new collection file; ``FileExistsError`` if the name is taken, see :func:`same_name`;
        ``ValueError`` if not every system can have it."""
        filename = sanitize_collection_filename(filename)
        check_new_collection_name(filename)
        with exclusive_files(os.path.join(self.data_dir, filename)):
            if _names_like(self.data_dir, filename):
                raise FileExistsError(f"Collection file {filename} already exists.")
            self.save_collection(collection, filename, save_as=True, new=True)

    @staticmethod
    def _merged_copy(collection: Collection, base: dict, theirs: dict, filename: str,
                     prefer_mine: bool = False) -> Collection:
        """A new collection with base -> theirs plus base -> collection (#585).

        ``prefer_mine`` resolves conflicts in favour of ``collection`` and still
        keeps every other change made elsewhere ("Overwrite with mine").
        """
        mine = audit_snapshots.collection_snapshot(collection)
        if mine == base:
            merged = theirs
        else:
            merged = merge_collection_snapshots(base, mine, theirs, f"Collection {filename}", prefer_mine=prefer_mine)
        rebuilt = audit_snapshots.collection_from_full(
            {"meta": merged["meta"], "cards": merged["entries"], "storage": merged["storage"]}
        )
        logger.info(f"Merged changes made elsewhere into {filename} before saving")
        return Collection(name=merged["meta"].get("name") or collection.name,
                          description=merged["meta"].get("description"),
                          cards=rebuilt.cards, storage_definitions=rebuilt.storage_definitions)

    @contextmanager
    def collection_lock(self, filename: str) -> Iterator[None]:
        """Hold the collection file's lock across a load -> change -> save. Raises
        :class:`CollectionBusyError` if another process keeps it for too long."""
        filename = sanitize_collection_filename(filename)
        with exclusive_files(os.path.join(self.data_dir, filename)):
            yield

    def load_with_revision(self, filename: str) -> Tuple[Collection, Optional[str]]:
        """A collection and the revision it has. Only reads, so it never waits for a save, here or in another process."""
        while True:
            revision = self.collection_revision(filename)
            collection = self.load_collection(filename)
            if self.collection_revision(filename) == revision:
                return collection, revision

    def collection_revision(self, filename: str) -> Optional[str]:
        """Short id of the stored content; it changes with every change of the
        file, whoever made it. ``None`` if there is no such file."""
        return self._file_revision(os.path.join(self.data_dir, sanitize_collection_filename(filename)))

    @staticmethod
    def _file_revision(path: str) -> Optional[str]:
        try:
            with open(path, 'rb') as f:
                return revision_of(f.read())
        except FileNotFoundError:
            return None

    def check_revision(self, filename: str, expected: Optional[Iterable[str]]) -> None:
        """Raise :class:`RevisionError` unless the file is at one of the ``expected``
        revisions (``None``: any). Call it under the file's lock."""
        if expected is None:
            return
        current = self.collection_revision(filename)
        if current is not None and current not in expected:
            raise RevisionError(sanitize_collection_filename(filename), current)

    def update_collection(self, filename: str, mutate: Callable[[Collection], Any]) -> Tuple[Collection, Any]:
        """Load, change and save a collection as one locked step.

        ``mutate(collection)`` changes the collection in place and returns a
        truthy value when it changed something (the collection is then saved).
        Returns ``(collection, result)``. Concurrent updates of the same file
        are applied one after the other, so none is lost.
        """
        with self.collection_lock(filename):
            collection = self.load_collection(filename)
            result = mutate(collection)
            if result:
                self.save_collection(collection, filename)
            return collection, result

    def delete_collection(self, filename: str, expected: Optional[Iterable[str]] = None) -> None:
        """Delete a collection file and record it in the audit history.

        The scans are told first: a stop in the middle must not look to them as if the copies had vanished."""
        filename = sanitize_collection_filename(filename)
        filepath = os.path.join(self.data_dir, filename)
        if not os.path.exists(filepath):
            raise FileNotFoundError(f"Collection file {filename} not found.")
        with exclusive_files(filepath), audit.batch() as change:
            self.check_revision(filename, expected)
            before = self._collection_snapshot_on_disk(filename, filepath)
            into = self._merges("into", filename)  # its copies may live on in a merged collection
            self._changelog(filename, "put_aside", (before or {}).get("entries"))
            self._tell_scans("collection_deleted", filename, change, into)
            try:
                os.remove(filepath)
            except OSError:
                self._tell_scans("collection_back", filename, self.collection_revision(filename), change, list((before or {}).get("entries", {})), filename)
                raise
            self._remember_collection_snapshot(filepath, None)
            audit_snapshots.record_collection_change(filename, before, None, {"merged_into": into.file} if into else None)
            self._merges("deleted", filename, into, change)
            self._tell(self.delete_listeners, filename, change)  # first: whoever hears the news asks which one is open now
            live.publish(f"collection:{filename}", "removed", {"file": filename})

    def holds(self, filename: str, text: str) -> bool:
        """Whether the file is there with exactly this content."""
        try:
            with open(os.path.join(self.data_dir, filename), encoding="utf-8") as file:
                return file.read() == text
        except (FileNotFoundError, UnicodeDecodeError):
            return False

    def bring_back_collection(self, filename: str, text: str, deleted_by: str, was: Optional[str] = None,
                              deleted_at: Optional[str] = None) -> None:
        """Put a deleted collection back as it was. ``deleted_by``: the history group of the deletion. ``was``: its
        file name then, if it comes back under another one, and ``deleted_at`` the moment until when it had it.
        If the file is there already with this content, an earlier try was stopped, and the rest of it is done."""
        was = was or filename
        filename = sanitize_collection_filename(filename)
        filepath = os.path.join(self.data_dir, filename)
        with exclusive_files(filepath):
            there = _names_like(self.data_dir, filename)
            if there and (there != [filename] or not self.holds(filename, text)):
                raise FileExistsError(f"Collection file {filename} already exists.")
            if not there:
                self._atomic_write_text(filepath, lambda file: file.write(text), new=True)
            after = self._collection_snapshot_on_disk(filename, filepath)
            self._remember_collection_snapshot(filepath, after)
            self._changelog(filename, "follow_new_file", (after or {}).get("entries"))
            audit_snapshots.record_collection_change(filename, None, after, {"restores": deleted_by, **({"was": was, "until": deleted_at} if was != filename else {})})
            self._tell_scans("collection_back", filename, self.collection_revision(filename), deleted_by, list((after or {}).get("entries", {})), was)
            live.publish(f"collection:{filename}", "changed", {"file": filename})
            self._merges("back", filename, deleted_by, was)
            self._tell(self.back_listeners, was, filename, deleted_by)

    def _merges(self, what: str, *names: Any) -> Any:
        """What is known about merged collections. The change itself must not fail because of it."""
        try:
            from src.services.collection_merges import CollectionMerges
            return getattr(CollectionMerges(self), what)(*names)
        except Exception:
            logger.exception("The record of a merge could not follow the change of %s", names[0])
            return None

    @staticmethod
    def _tell(listeners: list, *names: Any) -> None:
        for listener in listeners:
            try:
                listener(*names)
            except Exception:
                logger.exception("Something kept per collection did not follow the change of %s", names[0])

    def rename_collection(self, old_filename: str, new_filename: str, new_name: Optional[str] = None,
                          expected: Optional[Iterable[str]] = None) -> Collection:
        """Rename a collection file (and optionally its display name) as one locked step.

        The undo changelog moves with the file, and the history records the rename
        under both the old and the new filename (one correlation id), so either
        timeline leads to the other.
        """
        old_filename = sanitize_collection_filename(old_filename)
        new_filename = sanitize_collection_filename(new_filename)
        if not new_filename.endswith(('.json', '.yaml', '.yml')):
            raise ValueError("Unsupported file format")
        old_path = os.path.join(self.data_dir, old_filename)
        new_path = os.path.join(self.data_dir, new_filename)
        with moving_files(old_path, new_path):
            if not os.path.exists(old_path):
                raise FileNotFoundError(f"Collection file {old_filename} not found.")
            self.check_revision(old_filename, expected)
            if old_filename != new_filename:
                check_new_collection_name(new_filename)
            same_file = same_name(old_filename) == same_name(new_filename)
            if any(not os.path.samefile(os.path.join(self.data_dir, name), old_path)
                   for name in _names_like(self.data_dir, new_filename)):
                raise FileExistsError(f"Collection file {new_filename} already exists.")
            collection = self._read_collection_file(old_filename, old_path)
            old_name, old_revision = collection.name, self.collection_revision(old_filename)
            if new_name is not None:
                collection.name = new_name
            if old_filename == new_filename and collection.name == old_name:
                return collection
            before, after = {"filename": old_filename, "name": old_name}, {"filename": new_filename, "name": collection.name}
            note = {"id": uuid.uuid4().hex, "before": before, "after": after, "revision": old_revision, "log": self._changelog_of(old_filename),
                    "change": audit.current_correlation_id() or new_correlation_id(), "at": datetime.now(timezone.utc).isoformat(),
                    "actor": asdict(get_current_actor())}
            write = self._collection_writer(collection, new_filename)
            if old_filename == new_filename:
                self._atomic_write_text(new_path, write)
            else:
                self._atomic_write_text(self._rename_note(note["id"]), lambda file: json.dump(note, file, ensure_ascii=False), new=True)
                try:
                    self._write_renamed(old_path, new_path, write, same_file)
                except Exception:
                    self._forget_rename(note["id"])
                    raise
            self._follow_rename(note, collection)
        return collection

    @staticmethod
    def _collection_writer(collection: Collection, filename: str) -> Callable[[Any], None]:
        data = collection.model_dump(mode='json')
        return (lambda file: json.dump(data, file, indent=2)) if filename.endswith('.json') else (lambda file: yaml.safe_dump(data, file))

    def _write_renamed(self, old_path: str, new_path: str, write: Callable[[Any], None], same_file: bool) -> None:
        """All of it, or everything is as before."""
        if same_file:
            _rename_in_place(old_path, new_path)
            try:
                self._atomic_write_text(new_path, write)
            except Exception:
                _rename_in_place(new_path, old_path)
                raise
            return
        self._atomic_write_text(new_path, write, new=True)
        try:
            os.remove(old_path)
        except Exception:
            os.remove(new_path)
            raise

    def _follow_rename(self, note: Dict[str, Any], collection: Collection, again: bool = False) -> None:
        """Whatever belongs to a collection goes along to its new file, which is written. ``again``: the server was stopped
        in the middle of this, so a part of it may be done already."""
        (old_filename, old_name), (new_filename, name) = ((note[side]["filename"], note[side]["name"]) for side in ("before", "after"))
        self._remember_collection_snapshot(os.path.join(self.data_dir, old_filename), None)
        self._remember_collection_snapshot(os.path.join(self.data_dir, new_filename), audit_snapshots.collection_snapshot(collection))
        if not (again and note["log"] and not self._changelog_of(old_filename)):
            self._move_changelog(old_filename, new_filename)
        self._merges("renamed", old_filename, new_filename)
        self._tell(self.rename_listeners, old_filename, new_filename)
        written = {entry.get("entity_id") for entry in self._recorded(note)} if again else set()
        summary = f"Renamed collection {old_filename} ({old_name}) to {new_filename} ({name})"
        with audit.batch("Rename collection", correlation_id=note["change"]):
            for filename, about in ((new_filename, {"renamed_from": old_filename}), (old_filename, {"renamed_to": new_filename})):
                if filename not in written:
                    audit.record("collection", filename, "rename", before=note["before"], after=note["after"], summary=summary, metadata=about)
                    written.add(filename)
        self._tell_scans("collection_renamed", old_filename, new_filename, note["revision"], self.collection_revision(new_filename), note["id"])
        self._forget_rename(note["id"])
        live.publish(f"collection:{old_filename}", "renamed", {"file": new_filename})

    @staticmethod
    def _recorded(note: Dict[str, Any]) -> Iterator[Dict[str, Any]]:
        """What the history has of this rename."""
        old, new = note["before"]["filename"], note["after"]["filename"]
        start = datetime.fromisoformat(note["at"])
        start = start.replace(microsecond=start.microsecond // 1000 * 1000)  # history keeps milliseconds
        for entry in audit.iter_entries():
            if datetime.fromisoformat(entry["timestamp"]) < start:
                return
            if entry.get("correlation_id") != note["change"] or entry.get("entity_type") != "collection" or entry.get("action") != "rename":
                continue
            # A history group may contain several renames. Only the two sides of this one count.
            about = entry.get("metadata") or {}
            if (entry.get("entity_id") == new and about.get("renamed_from") == old
                    or entry.get("entity_id") == old and about.get("renamed_to") == new):
                yield entry

    @staticmethod
    def _changelog_of(filename: str) -> bool:
        from src.core.changelog_manager import changelog_manager
        return os.path.exists(changelog_manager._get_filepath(filename))

    def _rename_note(self, note_id: str) -> str:
        """Written before a rename and removed after its last step, so that the next start can complete it."""
        return os.path.join(self.data_dir, _RENAMES, f"{note_id}.json")

    def _forget_rename(self, note_id: str) -> None:
        try:
            os.remove(self._rename_note(note_id))
        except FileNotFoundError:
            pass
        except OSError as error:
            logger.warning("The note about a finished rename could not be removed: %s", error)

    def finish_renames(self) -> None:
        """Complete the renames in the middle of which the server was stopped, or take them back, so that each collection
        is there once. Call it once at the start."""
        self._give_names_back()
        folder = os.path.join(self.data_dir, _RENAMES)
        for name in sorted(os.listdir(folder)) if os.path.isdir(folder) else ():
            if not name.endswith(".json"):
                continue
            try:
                self._finish_rename(os.path.join(folder, name))
            except Exception:  # one of them must not keep the others from their turn
                logger.exception("The interrupted rename %s could not be completed", name)

    def _finish_rename(self, path: str) -> None:
        def read() -> Optional[Dict[str, Any]]:
            try:
                with open(path, encoding="utf-8") as file:
                    return json.load(file)
            except FileNotFoundError:
                return None

        note = read()
        if note is None:
            return
        old, new = note["before"]["filename"], note["after"]["filename"]
        old_path, new_path = os.path.join(self.data_dir, old), os.path.join(self.data_dir, new)
        with moving_files(old_path, new_path):
            if read() is None:  # another process was only renaming it, and is done
                return
            there = os.listdir(self.data_dir)
            if new not in there:  # it was not begun
                self._forget_rename(note["id"])
                return
            # History is written only after removing the old file. If that name exists again,
            # it belongs to another collection, even when somebody copied the new file exactly.
            # With only the new file, still finish what follows the history (notably the scans).
            if old in there and next(self._recorded(note), None) is not None:
                self._forget_rename(note["id"])
                return
            collection = self._read_collection_file(new, new_path)
            as_named = collection.model_copy(update={"name": note["after"]["name"]})
            if old in there:
                was = self._read_collection_file(old, old_path).model_copy(update={"name": note["after"]["name"]})
                if was.model_dump(mode="json") != collection.model_dump(mode="json"):
                    summary = f"The rename of {old} to {new} was interrupted and one of the two changed since, so both were kept"
                    logger.warning(summary)
                    audit.record("collection", new, "rename", before=note["before"], after=note["after"], summary=summary, metadata={"interrupted": True})
                    self._forget_rename(note["id"])
                    return
                os.remove(old_path)
            elif collection.name != as_named.name and self.collection_revision(new) == note["revision"]:  # only its file has the new name yet
                self._atomic_write_text(new_path, self._collection_writer(as_named, new))
                collection = as_named
            with acting_as(Actor(**note["actor"])):
                self._follow_rename(note, collection, again=True)
            logger.warning("The rename of %s to %s was interrupted. It is completed now", old, new)

    def _give_names_back(self) -> None:
        """A rename that only changes capitals went via ``<old name>.renaming``. If the server was stopped just then, the
        collection is there under no name: it gets its old one back."""
        for left in (os.listdir(self.data_dir) if os.path.isdir(self.data_dir) else ()):
            name = left.removesuffix(_RENAMING)
            if name == left or not name.endswith((".json", ".yaml", ".yml")):
                continue
            path = os.path.join(self.data_dir, name)
            try:
                with exclusive_files(path):
                    if not os.path.exists(path + _RENAMING):  # another process was only renaming it
                        continue
                    if _names_like(self.data_dir, name):  # the new one was written: this is the state before it
                        kept = f"{path}.before-{time.strftime('%Y%m%d%H%M%S')}"
                        move_to_new(path + _RENAMING, kept)  # it must not come back once the collection is deleted
                        logger.warning("The rename of %s was interrupted. The state before it is kept in %s", name, kept)
                    else:
                        move_to_new(path + _RENAMING, path)
                        logger.warning("The rename of %s was interrupted. It has its old name again", name)
            except Exception:  # one of them must not keep the others from their turn
                logger.exception("The interrupted rename of %s could not be taken back", name)

    def _tell_scans(self, what: str, *change: Any) -> None:
        """Note which copies moved, for the scans linked to them. The collection is written
        already, so nothing that fails here may reach the caller."""
        try:
            from src.services import scan_journal
            getattr(scan_journal, what)(self.data_dir, *change)
        except Exception:
            logger.exception("Could not note for the scans what changed in %s", change[0])

    @staticmethod
    def _changelog(filename: str, step: str, content: Any) -> None:
        from src.core.changelog_manager import changelog_manager
        try:
            getattr(changelog_manager, step)(filename, content)
        except OSError as exc:
            logger.warning(f"The undo changelog of {filename} could not follow: {exc}")

    @staticmethod
    def _move_changelog(old_filename: str, new_filename: str) -> None:
        if old_filename == new_filename:
            return
        from src.core.changelog_manager import changelog_manager
        old_log = changelog_manager._get_filepath(old_filename)
        new_log = changelog_manager._get_filepath(new_filename)
        try:
            if os.path.exists(new_log) and not (os.path.exists(old_log) and os.path.samefile(old_log, new_log)):
                changelog_manager.put_aside(new_filename)  # of a file that is gone
            if os.path.exists(old_log):
                os.replace(old_log, new_log)
        except OSError as exc:
            logger.warning(f"Could not move the undo changelog of {old_filename}: {exc}")

    # --- Deck Management ---

    def _resolve_safe_deck_path(self, *parts: str) -> str:
        """Resolve a path under self.decks_dir and guarantee it cannot escape."""
        root_real = os.path.realpath(self.decks_dir)
        candidate = os.path.realpath(os.path.join(self.decks_dir, *parts))
        if candidate != root_real and not candidate.startswith(root_real + os.sep):
            raise ValueError("Deck path escapes decks directory")
        return candidate

    def _resolve_safe_deck_file(
        self,
        group: str,
        filename: str,
        *,
        create_dir: bool = False,
    ) -> Tuple[str, str, str]:
        """Validate group + filename and ensure the final .ydk path stays strictly inside self.decks_dir."""
        clean_group = self.normalize_deck_group(group)
        known = self._deck_in(clean_group, str(filename or ''))
        clean_filename = known or self._sanitize_deck_filename(filename)
        if known is None and create_dir:
            check_new_name(clean_filename)
        return clean_group, clean_filename, self._deck_file_path(clean_group, clean_filename, create_dir=create_dir)

    def _deck_file_path(self, clean_group: str, name: str, *, create_dir: bool = False) -> str:
        """Path of a deck whose names are known to be good, strictly inside self.decks_dir."""
        group_dir = self._get_group_dir(clean_group, create=create_dir)
        filepath = os.path.join(group_dir, name)
        root_real = os.path.realpath(self.decks_dir)
        file_real = os.path.realpath(filepath)
        if file_real == root_real or not file_real.startswith(root_real + os.sep):
            raise ValueError("Deck file path escapes decks directory")
        return filepath

    def _deck_in(self, clean_group: str, name: str) -> Optional[str]:
        if name.startswith('.') or not name.lower().endswith('.ydk'):
            return None
        return _name_on_disk(self._get_group_dir(clean_group, create=False), name)

    def resolve_deck(self, name: str, group: Optional[str] = 'main') -> Tuple[str, str, bool]:
        """``(folder, filename, exists)`` of the deck a request means, as they are written on the disk.

        The one way from a request to a file: the name with or without ``.ydk``, in any case, accents
        stored either way. A deck that is not there gets the name it would have; ``ValueError`` if
        no deck can have it.
        """
        clean_group = self.normalize_deck_group(group)
        raw = str(name or '')
        for wanted in (raw, f"{raw}.ydk", raw.strip(), f"{raw.strip()}.ydk"):
            known = self._deck_in(clean_group, wanted)
            if known is not None:
                self._deck_file_path(clean_group, known)
                return clean_group, known, True
        return clean_group, self.new_deck_filename(raw), False

    def free_deck_name(self, group: str, filename: str) -> str:
        """``filename``, or with a number if the folder has it already."""
        stem, number = filename[:-4], 2
        while self.deck_name_is_taken(group, filename):
            filename, number = _numbered(stem, f" ({number})"), number + 1
        return filename

    def deck_name_is_taken(self, group: str, filename: str) -> bool:
        """Whether a new deck of this name would be refused in a folder."""
        folder = self.decks_dir if group == 'main' else self._resolve_safe_deck_path(*group.split('/'))
        return bool(_names_like(folder, filename))

    def new_deck_filename(self, name: str) -> str:
        """The file name for a new deck or a new name, as it was typed; ``ValueError`` if it cannot be one."""
        raw = str(name or '').strip()
        clean = self._sanitize_deck_filename(raw if raw.lower().endswith('.ydk') else f"{raw}.ydk")
        check_new_name(clean)
        return clean

    def list_deck_groups(self) -> List[str]:
        """Returns a sorted list of available deck groups across nested folders. 'main' is always included."""
        groups = ['main']
        if not os.path.exists(self.decks_dir):
            return groups

        root_real = os.path.realpath(self.decks_dir)

        def _walk(current_dir: str, rel_parts: List[str]) -> None:
            if len(rel_parts) >= MAX_DECK_FOLDER_DEPTH:
                return
            try:
                entries = sorted(os.scandir(current_dir), key=lambda e: e.name)
            except OSError:
                return
            for entry in entries:
                if entry.name.startswith('.'):
                    continue
                if not entry.is_dir(follow_symlinks=False):
                    continue
                if not rel_parts and entry.name.lower() == 'main':
                    continue
                child_real = os.path.realpath(entry.path)
                if not child_real.startswith(root_real + os.sep):
                    continue
                next_parts = rel_parts + [entry.name]
                groups.append("/".join(next_parts))
                _walk(entry.path, next_parts)

        _walk(self.decks_dir, [])
        return sorted(groups)

    def normalize_deck_group(self, group: Optional[str]) -> str:
        """The deck folder a request means (``/`` nests, up to MAX_DECK_FOLDER_DEPTH).

        A folder that exists is meant by its name on the disk, whatever characters are in it, and
        is returned as it is written there. Any other name must be one a new folder can have;
        nothing is left out of a name silently, so a request never ends in another folder.
        """
        raw = '' if group is None else str(group)
        if not raw.strip() or raw.strip().lower() == 'main':
            return 'main'
        segments = raw.split('/')
        if len(segments) > MAX_DECK_FOLDER_DEPTH:
            raise ValueError(f"Deck folder nesting exceeds maximum depth of {MAX_DECK_FOLDER_DEPTH}")
        if segments[0].strip().lower() == 'main':
            raise ValueError("Cannot nest folders under reserved 'main' group")

        names: List[str] = []
        for segment in segments:
            directory = os.path.join(self.decks_dir, *names)
            known = _name_on_disk(directory, segment) or _name_on_disk(directory, segment.strip())
            if known is None or known.startswith('.') or not os.path.isdir(os.path.join(directory, known)):
                known = _new_folder_name(segment)
            names.append(known)
        return "/".join(names)

    def new_place_of_group(self, old_group: str, new_group: str) -> str:
        """Where a folder shall go: the parent as it is on the disk, the last name as it was typed."""
        parent, slash, leaf = str(new_group or '').strip().rpartition('/')
        if not slash and leaf.lower() == 'main':
            return 'main'
        leaf = leaf if leaf == old_group.rpartition('/')[2] else _new_folder_name(leaf)
        if not slash:
            return leaf
        place = f"{self.normalize_deck_group(parent)}/{leaf}"
        if place.startswith('main/'):
            raise ValueError("Cannot nest folders under reserved 'main' group")
        return place

    def _sanitize_deck_filename(self, filename: str) -> str:
        """Returns a safe .ydk filename without path components."""
        raw_filename = str(filename or '').strip()
        _validate_no_traversal(raw_filename, allow_slash=False, label="Deck filename")
        clean_filename = os.path.basename(raw_filename)
        if not clean_filename or clean_filename in {'.', '..'} or clean_filename.startswith('.'):
            raise ValueError("Invalid deck filename")
        if clean_filename != raw_filename:
            raise ValueError("Deck filename cannot include path separators")
        if not clean_filename.lower().endswith('.ydk'):
            raise ValueError("Deck filename must end with .ydk")
        _check_length(clean_filename)
        return clean_filename

    def _get_group_dir(self, group: str, *, create: bool = True) -> str:
        """Helper to get the directory for a deck group."""
        clean_group = self.normalize_deck_group(group)
        if clean_group == 'main':
            if create:
                os.makedirs(self.decks_dir, exist_ok=True)
            return self.decks_dir

        group_dir = self._resolve_safe_deck_path(*clean_group.split('/'))
        if create:
            os.makedirs(group_dir, exist_ok=True)
        return group_dir

    @_deck_names_locked
    def create_deck_group(self, group: str) -> str:
        """Creates a deck group folder (including nested paths) and returns the normalized group path."""
        clean_group = self.normalize_deck_group(group)
        existed = os.path.isdir(self._get_group_dir(clean_group, create=False))
        self._get_group_dir(clean_group, create=True)
        if not existed:
            audit.record("deck_folder", clean_group, "create", before=None,
                         after={"folder": clean_group}, summary=f"Created deck folder {clean_group}")
        return clean_group

    @_deck_names_locked
    def rename_deck_group(self, old_group: str, new_group: str) -> str:
        """Atomically rename or relocate a deck group folder."""
        clean_old = self.normalize_deck_group(old_group)
        clean_new = self.new_place_of_group(clean_old, new_group)

        if clean_old == 'main' or clean_new == 'main':
            raise ValueError("Cannot rename the root 'main' deck group")
        if clean_old == clean_new:
            raise ValueError("Source and destination deck groups must be different")
        if clean_new.startswith(clean_old + '/'):
            raise ValueError("Cannot move a folder into its own descendant")

        raw_old_dir = os.path.join(self.decks_dir, *clean_old.split('/'))
        if os.path.islink(raw_old_dir):
            raise ValueError("Refusing to rename symlinked deck group")

        old_dir = self._get_group_dir(clean_old, create=False)
        if not os.path.isdir(old_dir):
            raise FileNotFoundError(f"Deck group '{clean_old}' not found")

        # Ensure moving the subtree cannot push any nested descendant past MAX_DECK_FOLDER_DEPTH
        max_subtree_depth = 0
        for dirpath, dirnames, _ in os.walk(old_dir):
            dirnames[:] = [
                d for d in dirnames
                if not d.startswith('.') and not os.path.islink(os.path.join(dirpath, d))
            ]
            if dirpath != old_dir:
                rel = os.path.relpath(dirpath, old_dir)
                depth = len(rel.split(os.sep))
                if depth > max_subtree_depth:
                    max_subtree_depth = depth
        new_depth = len(clean_new.split('/'))
        if new_depth + max_subtree_depth > MAX_DECK_FOLDER_DEPTH:
            raise ValueError(
                f"Renaming deck group would exceed maximum folder depth of {MAX_DECK_FOLDER_DEPTH}"
            )

        new_dir = self._resolve_safe_deck_path(*clean_new.split('/'))
        new_parent = os.path.dirname(new_dir)
        others = [name for name in _names_like(new_parent, os.path.basename(new_dir))
                  if os.path.join(new_parent, name) != old_dir]
        if others:
            raise FileExistsError(f"Deck group '{clean_new}' already exists")
        case_only_rename = new_parent == os.path.dirname(old_dir) and same_name(clean_old) == same_name(clean_new)

        os.makedirs(new_parent, exist_ok=True)
        old_files = deck_files_under(old_dir)
        new_files = [os.path.join(new_dir, os.path.relpath(p, old_dir)) for p in old_files]
        with locks_for(old_files + new_files):
            self._rename_group_dir_locked(old_dir, new_dir, new_parent, case_only_rename)
        audit.record("deck_folder", clean_old, "rename", before={"folder": clean_old},
                     after={"folder": clean_new}, summary=f"Renamed deck folder {clean_old} to {clean_new}")
        return clean_new

    @staticmethod
    def _rename_group_dir_locked(old_dir: str, new_dir: str, new_parent: str, case_only_rename: bool) -> None:
        if case_only_rename:
            tmp_dir = tempfile.mkdtemp(prefix=".openyugi-rename-", dir=new_parent)
            os.rmdir(tmp_dir)
            os.rename(old_dir, tmp_dir)
            try:
                os.rename(tmp_dir, new_dir)
            except Exception:
                os.rename(tmp_dir, old_dir)
                raise
        else:
            os.rename(old_dir, new_dir)

    @_deck_names_locked
    def delete_deck_group(self, group: str, mode: str = "move_to_main",
                          details: Optional[Mapping[str, Mapping[str, Any]]] = None,
                          restore_ids: Optional[List[str]] = None,
                          errors: Optional[List[Dict[str, str]]] = None) -> List[Tuple[str, str, str]]:
        """Delete a deck group folder.

        Modes:
          - ``move_to_main``: moves all ``.ydk`` files in the subtree to ``main`` (with collision suffixing)
            and removes the folders. Returns ``[(old_group, old_filename, new_filename), ...]``.
          - ``delete_contents``: deletes the decks (an exact copy of each is kept) and the folders.

        Other files are never deleted: their folder stays, see :meth:`files_in_deck_group`.
        ``details`` maps ``folder/name.ydk`` to the tags, notes, ... kept with a deleted deck;
        ``restore_ids`` receives what :meth:`restore_deck` takes for each.
        ``errors`` receives ``folder``, ``filename`` and ``error`` of every deck that could not be moved or deleted.
        """
        clean_group = self.normalize_deck_group(group)
        if clean_group == 'main':
            raise ValueError("Cannot delete the root 'main' deck group")
        if mode not in {"move_to_main", "delete_contents"}:
            raise ValueError(f"Unsupported delete mode: {mode}")

        raw_group_dir = os.path.join(self.decks_dir, *clean_group.split('/'))
        if os.path.islink(raw_group_dir):
            raise ValueError("Refusing to delete symlinked deck group")

        group_dir = self._get_group_dir(clean_group, create=False)
        if not os.path.isdir(group_dir):
            raise FileNotFoundError(f"Deck group '{clean_group}' not found")

        root_real = os.path.realpath(self.decks_dir)
        target_real = os.path.realpath(group_dir)
        if target_real == root_real or not target_real.startswith(root_real + os.sep):
            raise ValueError("Refusing to delete path outside decks directory")

        affected = deck_files_under(group_dir)
        if mode == "move_to_main" and os.path.isdir(self.decks_dir):
            affected += [os.path.join(self.decks_dir, f) for f in os.listdir(self.decks_dir)
                         if f.lower().endswith('.ydk')]
        with locks_for(affected):
            return self._delete_deck_group_locked(clean_group, mode, group_dir, details or {},
                                                  restore_ids if restore_ids is not None else [],
                                                  errors if errors is not None else [])

    def _delete_deck_group_locked(self, clean_group: str, mode: str, group_dir: str,
                                  details: Mapping[str, Mapping[str, Any]],
                                  restore_ids: List[str], errors: List[Dict[str, str]]) -> List[Tuple[str, str, str]]:
        """Move or delete the decks one by one, then remove the folders that are empty.

        Only decks the app lists are touched. A folder with anything else in it stays.
        """
        moved: List[Tuple[str, str, str]] = []
        new_names = {(old_dir, name): new_name for old_dir, name, new_name in self.names_in_main(group_dir)}
        with audit.batch():
            for old_dir, name, path in self._decks_below(group_dir):
                deck_id = f"{old_dir}/{name}"
                try:
                    if mode == "delete_contents":
                        restore_ids.append(self._remove_deck_file(old_dir, name, path, details.get(deck_id),
                                                                  f"Deleted deck {deck_id} with its folder"))
                        continue
                    new_name = new_names[old_dir, name]
                    os.replace(path, self._resolve_safe_deck_path(new_name))
                except OSError as exc:
                    logger.error(f"Deck {deck_id} stays in its folder: {exc}")
                    errors.append({"folder": old_dir, "filename": name, "error": exc.strerror or str(exc)})
                    continue
                moved.append((old_dir, name, new_name))
                audit.record("deck", deck_id, "move", before={"deck": deck_id}, after={"deck": f"main/{new_name}"},
                             summary=f"Moved deck {name} from {old_dir} to main (folder deleted)")

            self._remove_empty_folders(group_dir)
            left = self.files_in_deck_group(clean_group)
            stays = left is not None
            reason = "; ".join(f"{e['folder']}/{e['filename']} could not be taken out ({e['error']})"
                               for e in errors) or "it has other files"
            audit.record("deck_folder", clean_group, "update" if stays else "delete",
                         before={"folder": clean_group, "mode": mode},
                         after={"folder": clean_group, "other_files": len(left) - len(errors)} if left is not None else None,
                         summary=(f"{'Deleted the decks in' if mode == 'delete_contents' else 'Moved the decks to the main folder out of'} deck folder {clean_group}; it stays: {reason}"
                                  if stays else f"Deleted deck folder {clean_group}{' with its decks' if mode == 'delete_contents' else ', its decks moved to the main folder'}"),
                         metadata={"moved": len(moved), "deleted_decks": len(restore_ids), **({"errors": errors} if errors else {})})
        return moved

    def names_in_main(self, group_dir: str) -> List[Tuple[str, str, str]]:
        """``(folder, filename, new filename)`` of a folder's decks if they are all moved to the root."""
        taken = {same_name(f) for f in os.listdir(self.decks_dir)}
        found: List[Tuple[str, str, str]] = []
        for old_dir, name, _path in self._decks_below(group_dir):
            new_name, suffix = name, 2
            while same_name(new_name) in taken:
                new_name = _numbered(name[:-4], f" ({suffix})")
                suffix += 1
            taken.add(same_name(new_name))
            found.append((old_dir, name, new_name))
        return found

    def _decks_below(self, group_dir: str) -> List[Tuple[str, str, str]]:
        """``(folder, filename, path)`` of the decks the app lists in a folder and its subfolders."""
        found: List[Tuple[str, str, str]] = []
        for dirpath, dirnames, filenames in os.walk(group_dir):
            folder = os.path.relpath(dirpath, self.decks_dir).replace(os.sep, '/')
            too_deep = folder.count('/') + 1 >= MAX_DECK_FOLDER_DEPTH
            dirnames[:] = [] if too_deep else sorted(d for d in dirnames if not d.startswith('.'))
            for name in sorted(filenames):
                path = os.path.join(dirpath, name)
                if name.lower().endswith('.ydk') and not name.startswith('.') and not os.path.islink(path):
                    found.append((folder, name, path))
        return found

    @staticmethod
    def _remove_empty_folders(group_dir: str) -> None:
        """Remove folders without content, deepest first. Never removes a file, except the
        ``.DS_Store`` macOS puts into every opened folder, and only where nothing else is."""
        for dirpath, _dirnames, _filenames in os.walk(group_dir, topdown=False):
            try:
                if os.listdir(dirpath) == [".DS_Store"]:
                    os.remove(os.path.join(dirpath, ".DS_Store"))
                os.rmdir(dirpath)
            except OSError:  # something is in it: it stays
                continue

    def files_in_deck_group(self, group: str) -> Optional[List[str]]:
        """Everything that is in the folder of exactly this name and its subfolders, as paths inside it.

        ``None``: there is no such folder (any more); a similar one is not meant."""
        group_dir = self._resolve_safe_deck_path(*group.split('/'))
        if not os.path.isdir(group_dir):
            return None
        found: List[str] = []
        for dirpath, dirnames, filenames in os.walk(group_dir):
            links = [d for d in dirnames if os.path.islink(os.path.join(dirpath, d))]
            found += [os.path.relpath(os.path.join(dirpath, name), group_dir).replace(os.sep, '/')
                      for name in filenames + links if name != ".DS_Store"]
        return sorted(found)

    def list_decks(self, group: str = 'main') -> List[str]:
        """Returns a list of available deck filenames in a specific group."""
        group_dir = self._get_group_dir(group, create=False)
        if not os.path.isdir(group_dir):
            return []
        files = [f for f in os.listdir(group_dir) if f.lower().endswith('.ydk') and not f.startswith('.')]
        return files

    def load_deck(self, filename: str, group: str = 'main') -> Deck:
        """Loads a deck from a .ydk file in a specific group."""
        clean_group, filename, filepath = self._resolve_safe_deck_file(group, filename, create_dir=False)
        logger.info(f"Loading deck: {filename} from group {clean_group}")
        if not os.path.exists(filepath):
            logger.error(f"Deck file {filename} not found.")
            raise FileNotFoundError(f"Deck file {filename} not found.")

        deck = Deck(name=filename[:-4] if filename.lower().endswith('.ydk') else filename)

        try:
            with open(filepath, 'rb') as f:
                content = f.read()
            deck._revision = revision_of(content)
            for section, cards in ydk.read_sections(ydk.decode(content)).items():
                setattr(deck, section, cards)
            deck._base_sections = audit_snapshots.deck_sections(deck)
            deck._base_path = self._path_key(filepath)
            return deck
        except Exception as e:
            logger.error(f"Error loading deck {filename}: {e}")
            raise

    def _is_same_deck(self, loaded_from: Optional[str], filepath: str) -> bool:
        """Whether a deck was read from ``filepath``, also if only the case of a name has changed since."""
        target = self._path_key(filepath)
        if loaded_from is None or loaded_from == target:
            return loaded_from is not None
        if same_name(loaded_from) != same_name(target):
            return False
        try:
            return not os.path.exists(loaded_from) or os.path.samefile(loaded_from, target)
        except OSError:  # only one of them is there: two decks on a disk that tells the names apart
            return False

    @staticmethod
    def _check_name_is_free(group: str, filename: str, filepath: str) -> None:
        if _names_like(os.path.dirname(filepath), filename):
            raise FileExistsError(f"A deck with the name '{filename[:-4]}' already exists in the folder '{group}'")

    @_deck_names_locked_if_new
    def save_deck(self, deck: Deck, filename: str, group: str = 'main', *, force: bool = False,
                  create: bool = False, expected: Optional[Iterable[str]] = None) -> Deck:
        """Atomically saves a deck to a .ydk file in a specific group.

        If the file changed since ``deck`` was loaded (or last saved), the other
        side's additions and removals are merged into ``deck`` (in place) before
        writing, so they are not lost (#585). ``force=True`` overwrites.
        ``expected``: the revisions the caller may replace; if the file is at another
        one, or gone, :class:`RevisionError` is raised and nothing is written.
        ``create=True`` is for a new deck: ``FileExistsError`` if one of that name is there.
        Returns ``deck``.
        """
        clean_group, filename, filepath = self._resolve_safe_deck_file(group, filename, create_dir=True)
        if create:
            self._check_name_is_free(clean_group, filename, filepath)
        logger.info(f"Saving deck: {filename} to group {clean_group}")

        def _write(f):
            f.write("#created by OpenYugi\n")
            f.write("#main\n")
            for card_id in deck.main:
                f.write(f"{card_id}\n")

            f.write("#extra\n")
            for card_id in deck.extra:
                f.write(f"{card_id}\n")

            f.write("!side\n")
            for card_id in deck.side:
                f.write(f"{card_id}\n")

        with lock_for(filepath):
            if expected is not None:
                current = self._file_revision(filepath)
                if current not in expected:
                    raise RevisionError(filename, current)
            before = audit_snapshots.read_ydk_sections(filepath)
            base = deck._base_sections if self._is_same_deck(deck._base_path, filepath) else None
            if base is not None and before is None and not force:
                raise SaveConflictError(f"Deck {clean_group}/{filename}", [], gone=True)
            if not force and base is not None and before is not None and before != base:
                merged = merge_deck_sections(base, audit_snapshots.deck_sections(deck), before)
                deck.main, deck.extra, deck.side = merged["main"], merged["extra"], merged["side"]
                logger.info(f"Merged changes made elsewhere into deck {filename} before saving")
            try:
                self._atomic_write_text(filepath, _write, **({"new": True} if create else {}))
            except Exception as e:
                logger.error(f"Error saving deck {filename}: {e}")
                raise
            after = audit_snapshots.deck_sections(deck)
            deck._base_sections = {k: list(v) for k, v in after.items()}
            deck._base_path = self._path_key(filepath)
            deck._revision = self._file_revision(filepath)
            audit_snapshots.record_deck_save(
                audit_snapshots.deck_entity_id(clean_group, filename), before, after
            )
        return deck

    @_deck_names_locked_if_new
    def save_deck_content(self, content: Union[str, bytes], filename: str, group: str = 'main', *, create: bool = False):
        """Atomically saves raw .ydk content to a deck file in a specific group; bytes are written as they are.

        ``create=True`` is for a new deck: ``FileExistsError`` if one of that name is there.
        """
        clean_group, filename, filepath = self._resolve_safe_deck_file(group, filename, create_dir=True)
        if create:
            self._check_name_is_free(clean_group, filename, filepath)
        logger.info(f"Saving imported deck content: {filename} to group {clean_group}")

        with lock_for(filepath):
            before = audit_snapshots.read_ydk_sections(filepath)
            try:
                self._atomic_write_text(filepath, lambda f: f.write(content) if isinstance(content, str) else f.buffer.write(content),
                                        **({"new": True} if create else {}))
            except Exception as e:
                logger.error(f"Error saving deck content {filename}: {e}")
                raise
            after = audit_snapshots.read_ydk_sections(filepath) or {"main": [], "extra": [], "side": []}
            audit_snapshots.record_deck_save(
                audit_snapshots.deck_entity_id(clean_group, filename), before, after, action="import"
            )

    @_deck_names_locked
    def delete_deck(self, filename: str, group: str = 'main',
                    details: Optional[Mapping[str, Any]] = None) -> Optional[str]:
        """Delete a deck and return the id :meth:`restore_deck` brings it back with (``None``: no such deck).

        ``details`` (tags, notes, ...) are kept with it.
        """
        clean_group, filename, filepath = self._resolve_safe_deck_file(group, filename, create_dir=False)
        logger.info(f"Deleting deck: {filename} from group {clean_group}")
        with lock_for(filepath):
            if os.path.exists(filepath):
                return self._remove_deck_file(clean_group, filename, filepath, details,
                                              f"Deleted deck {audit_snapshots.deck_entity_id(clean_group, filename)}")
        logger.warning(f"Deck file {filename} not found for deletion.")
        return None

    def _remove_deck_file(self, group: str, filename: str, filepath: str,
                          details: Optional[Mapping[str, Any]], summary: str) -> str:
        """Remove a deck file under its lock. First an exact copy is kept in ``.deleted``: the
        history hides key-shaped text and knows no comment lines. No copy, no deletion."""
        copy_id = uuid.uuid4().hex
        copy_path = self._deleted_deck_path(copy_id)
        try:
            with open(filepath, 'rb') as f:
                content = f.read()
            kept = {"folder": group, "filename": filename, "details": dict(details or {}),
                    "mtime_ns": os.stat(filepath).st_mtime_ns, "content": base64.b64encode(content).decode("ascii")}
            self._atomic_write_text(copy_path, lambda f: json.dump(kept, f))
        except (OSError, ValueError) as exc:
            raise OSError(f"Not deleted: no copy for Undo could be saved ({getattr(exc, 'strerror', None) or exc})") from exc
        before = audit_snapshots.read_ydk_sections(filepath)
        try:
            os.remove(filepath)
        except OSError:
            with contextlib.suppress(OSError):
                os.remove(copy_path)
            raise
        audit.record("deck", audit_snapshots.deck_entity_id(group, filename), "delete", before=before, after=None,
                     summary=summary, metadata={"restore_id": copy_id})
        return copy_id

    def _deleted_deck_path(self, copy_id: str) -> str:
        if not re.fullmatch(r"[0-9a-f]{32}", copy_id):
            raise FileNotFoundError("Not a deck that can be brought back")
        return os.path.join(self.decks_dir, DELETED_DECKS_DIR, f"{copy_id}.json")

    def deleted_deck(self, copy_id: str) -> Dict[str, Any]:
        """The copy of a deleted deck: ``folder``, ``filename``, ``details``, ``mtime_ns`` and ``content``.

        ``folder`` is spelled as it is on the disk by now; what is not there any more keeps its old name.
        """
        try:
            with open(self._deleted_deck_path(copy_id), encoding="utf-8") as f:
                kept = json.load(f)
        except FileNotFoundError:
            raise FileNotFoundError("Not a deck that can be brought back") from None
        names: List[str] = []
        for name in kept["folder"].split('/') if kept["folder"] != 'main' else []:
            names.append(_name_on_disk(os.path.join(self.decks_dir, *names), name) or name)
        return {**kept, "folder": '/'.join(names) or 'main'}

    @_deck_names_locked
    def restore_deck(self, copy_id: str) -> Tuple[str, str]:
        """Bring a deleted deck back byte for byte, with its name and into its folder.

        Raises ``FileExistsError`` if a deck has that name by now; nothing is overwritten.
        """
        kept = self.deleted_deck(copy_id)
        group, filename = kept["folder"], kept["filename"]
        folder = self.decks_dir if group == 'main' else self._resolve_safe_deck_path(*group.split('/'))
        os.makedirs(folder, exist_ok=True)
        filepath = self._deck_file_path(group, filename)
        with lock_for(filepath):
            if _names_like(folder, filename):
                raise FileExistsError("A deck with that name exists by now")
            fd, temp = tempfile.mkstemp(prefix=".openyugi-", suffix=".tmp", dir=os.path.dirname(filepath))
            try:
                with os.fdopen(fd, 'wb') as f:
                    f.write(base64.b64decode(kept["content"]))
                    f.flush()
                    os.fsync(f.fileno())
                os.utime(temp, ns=(kept["mtime_ns"], kept["mtime_ns"]))
                os.replace(temp, filepath)
            except BaseException:
                if os.path.exists(temp):
                    os.remove(temp)
                raise
            deck_id = audit_snapshots.deck_entity_id(group, filename)
            audit.record("deck", deck_id, "create", before=None, after=audit_snapshots.read_ydk_sections(filepath),
                         summary=f"Brought back deck {deck_id}")
        return group, filename

    @_deck_names_locked
    def rename_deck(self, old_filename: str, new_filename: str, group: str = 'main') -> str:
        """Atomically rename a deck inside a group with case-insensitive collision checks."""
        clean_group, clean_old, old_path = self._resolve_safe_deck_file(group, old_filename, create_dir=False)
        clean_new = self._sanitize_deck_filename(new_filename)
        new_path = self._deck_file_path(clean_group, clean_new)
        group_dir = os.path.dirname(old_path)

        if not os.path.exists(old_path):
            raise FileNotFoundError(f"Deck file {clean_old} not found in group {clean_group}")
        if clean_old == clean_new:
            return clean_new
        with locks_for([old_path, new_path]):
            return self._rename_deck_locked(clean_group, clean_old, clean_new, old_path, new_path, group_dir)

    def _rename_deck_locked(self, clean_group, clean_old, clean_new, old_path, new_path, group_dir) -> str:
        if not os.path.exists(old_path):
            raise FileNotFoundError(f"Deck file {clean_old} not found in group {clean_group}")
        if any(name != clean_old for name in _names_like(group_dir, clean_new)):
            raise FileExistsError(f"Deck file {clean_new} already exists in group {clean_group}")

        if same_name(clean_old) == same_name(clean_new):
            fd, tmp_path = tempfile.mkstemp(prefix=".openyugi-rename-", suffix=".tmp", dir=group_dir)
            os.close(fd)
            os.remove(tmp_path)
            os.replace(old_path, tmp_path)
            try:
                move_to_new(tmp_path, new_path)
            except Exception:
                os.replace(tmp_path, old_path)
                raise
        else:
            move_to_new(old_path, new_path)

        audit.record("deck", audit_snapshots.deck_entity_id(clean_group, clean_old), "rename",
                     before={"deck": audit_snapshots.deck_entity_id(clean_group, clean_old)},
                     after={"deck": audit_snapshots.deck_entity_id(clean_group, clean_new)},
                     summary=f"Renamed deck {clean_old} to {clean_new} in {clean_group}")
        return clean_new

    @_deck_names_locked
    def duplicate_deck(
        self,
        filename: str,
        new_filename: Optional[str] = None,
        group: str = 'main',
        target_group: Optional[str] = None,
    ) -> str:
        """Duplicate a deck file atomically, auto-generating a unique '(Copy).ydk' name if omitted."""
        clean_group, clean_src, src_path = self._resolve_safe_deck_file(group, filename, create_dir=False)
        clean_target_group = self.normalize_deck_group(target_group if target_group is not None else clean_group)

        if not os.path.exists(src_path):
            raise FileNotFoundError(f"Deck file {clean_src} not found in group {clean_group}")

        dest_dir = self._get_group_dir(clean_target_group, create=True)

        if new_filename is None:
            stem = clean_src[:-4] if clean_src.lower().endswith('.ydk') else clean_src
            candidate = _numbered(stem, " (Copy)")
            counter = 2
            while _names_like(dest_dir, candidate):
                candidate = _numbered(stem, f" (Copy {counter})")
                counter += 1
            clean_dest = candidate
        else:
            clean_dest = self.new_deck_filename(new_filename)
            if _names_like(dest_dir, clean_dest):
                raise FileExistsError(f"Deck file {clean_dest} already exists in group {clean_target_group}")

        dest_path = self._deck_file_path(clean_target_group, clean_dest, create_dir=True)
        with locks_for([src_path, dest_path]):
            with open(src_path, 'rb') as f:
                content = ydk.decode(f.read())  # under the lock: a save may have landed meanwhile
            self._write_duplicate_locked(dest_path, content, clean_group, clean_src, clean_target_group, clean_dest)
        return clean_dest

    def _write_duplicate_locked(self, dest_path, content, clean_group, clean_src, clean_target_group, clean_dest):
        self._atomic_write_text(dest_path, lambda f: f.write(content), new=True)
        source_id = audit_snapshots.deck_entity_id(clean_group, clean_src)
        dest_id = audit_snapshots.deck_entity_id(clean_target_group, clean_dest)
        audit.record("deck", dest_id, "create", before=None, after=audit_snapshots.read_ydk_sections(dest_path),
                     summary=f"Duplicated deck {source_id} as {dest_id}", metadata={"duplicated_from": source_id})

    @_deck_names_locked
    def move_deck(self, filename: str, source_group: str, destination_group: str):
        """Atomically move a deck between groups (including nested folders) without overwriting another deck."""
        clean_source, filename, source_path = self._resolve_safe_deck_file(
            source_group, filename, create_dir=False
        )
        clean_dest = self.normalize_deck_group(destination_group)

        if clean_source == clean_dest:
            raise ValueError("Source and destination deck groups must be different")

        if not os.path.exists(source_path):
            raise FileNotFoundError(f"Deck file {filename} not found in group {clean_source}")

        destination_path = self._deck_file_path(clean_dest, filename, create_dir=True)
        if _names_like(os.path.dirname(destination_path), filename):
            raise FileExistsError(f"Deck file {filename} already exists in group {clean_dest}")

        logger.info(
            "Moving deck %s from group %s to group %s",
            filename,
            clean_source,
            clean_dest,
        )
        with locks_for([source_path, destination_path]):
            if not os.path.exists(source_path):
                raise FileNotFoundError(f"Deck file {filename} not found in group {clean_source}")
            if os.path.exists(destination_path):
                raise FileExistsError(f"Deck file {filename} already exists in group {clean_dest}")
            move_to_new(source_path, destination_path)
            self._record_deck_move(clean_source, clean_dest, filename)

    def _record_deck_move(self, clean_source: str, clean_dest: str, filename: str) -> None:
        audit.record("deck", audit_snapshots.deck_entity_id(clean_source, filename), "move",
                     before={"deck": audit_snapshots.deck_entity_id(clean_source, filename)},
                     after={"deck": audit_snapshots.deck_entity_id(clean_dest, filename)},
                     summary=f"Moved deck {filename} from {clean_source} to {clean_dest}")

    # --- UI State Persistence ---

    def load_ui_state(self) -> dict:
        """Loads UI state from the account's ``ui_state.json`` (beside its collections folder)."""
        filepath = self.ui_state_path
        if not os.path.exists(filepath):
            return {}
        try:
            with open(filepath, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception as e:
            logger.error(f"Error loading UI state: {e}")
            return {}

    def save_ui_state(self, state: dict):
        """Saves UI state to the account's ``ui_state.json``. Merges with existing state."""
        filepath = self.ui_state_path
        try:
            current = self.load_ui_state()
            current.update(state)
            self._atomic_write_text(filepath, lambda f: json.dump(current, f, indent=2))
        except Exception as e:
            logger.error(f"Error saving UI state: {e}")

# Listeners registered once at the start reach every account's instance.
SHARED_LISTENERS = ("rename_listeners", "delete_listeners", "storage_listeners", "merge_listeners", "back_listeners")


def _for_account(root: str) -> PersistenceManager:
    if root == user_scope.DATA_ROOT:  # the taken-over account: the original layout, created lazily
        return PersistenceManager(create_dirs=False)
    return PersistenceManager(os.path.join(root, "collections"), os.path.join(root, "decks"), create_dirs=True)


# Multi-user: one manager per account, chosen by the account of the operation (src/core/user_scope.py).
persistence = user_scope.UserScoped(_for_account, shared=SHARED_LISTENERS)
