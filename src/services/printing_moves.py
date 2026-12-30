"""Everything that names a printing follows when the catalog repair corrects its set code or rarity.

A record names a printing by card id and variant id, mostly with code and rarity beside it. Purchases, sales, openings
and products are in the ledger: they change with the collection as one operation (``operations.py``), and are undone with
it. Import drafts, the review queue, the last scans, orders of older versions, recorded prices and stated product links
follow as the last step of that operation; what they said before is kept, so that an undo puts it back. Only these names change: never an amount,
a date, a number of copies, or who sold it.
"""

from __future__ import annotations

import copy
import json
import logging
import os
import re
import threading
from collections import Counter
from contextlib import contextmanager
from dataclasses import astuple, dataclass, replace
from datetime import datetime
from typing import Any, Callable, Container, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence, Tuple

from src.core import rarities
from src.core.audit import audit
from src.core.file_locks import lock_for
from src.core.process_lock import process_lock
from src.services.ledger.service import Draft, LedgerService, Outcome
from src.services.sources import Unreadable, read_json, read_original, write_atomic, write_json

logger = logging.getLogger(__name__)

_DRAFT = re.compile(r"^imp-[0-9a-f]{12}$")
_SESSION = os.path.join("scans", "session.json")
_held = threading.local()
Place = Dict[str, Any]  # {"at": the way to the object, "old": values, "new": values}


@dataclass(frozen=True)
class Move:
    """One printing that is called something else now."""

    card_id: int
    old_id: str
    new_id: str
    set_code: str
    rarity: str
    old_code: str
    old_rarity: str
    others: Tuple[Tuple[str, str], ...] = ()  # code and rarity of other stacks that had the same inner id
    to_card: Optional[int] = None  # another card, if it was stored with the wrong one; then its picture is another too
    old_image: Optional[int] = None
    new_image: Optional[int] = None

    @property
    def home(self) -> int:
        """The card it belongs to now."""
        return self.to_card or self.card_id

    def back(self) -> "Move":
        return Move(self.home, self.new_id, self.old_id, self.old_code, self.old_rarity, self.set_code, self.rarity,
                    to_card=self.card_id if self.to_card else None, old_image=self.new_image, new_image=self.old_image)

    def beside(self, stacks: Iterable[Tuple[str, str]]) -> "Move":
        """``stacks``: code and rarity of every stack with the old inner id."""
        def key(code: str, rarity: str) -> Tuple[str, str]:
            return code.upper(), rarities.key(rarity)

        mine = {key(self.old_code, self.old_rarity), key(self.set_code, self.rarity)}  # what names the right one follows too
        return replace(self, others=tuple(sorted({key(*stack) for stack in stacks} - mine)))


class Moves:
    def __init__(self, moves: Iterable[Move], undoes: Optional[str] = None, repair: Optional["Moves"] = None):
        self.all = list(moves)
        self.undoes, self.repair = undoes, repair  # when the repair ran that these take back, and what it did
        self._ids = {(m.card_id, m.old_id): m for m in self.all}
        self._codes: Dict[Tuple[int, str], List[Move]] = {}
        for move in self.all:
            if (move.old_code, move.old_rarity) != (move.set_code, move.rarity) or move.to_card:
                self._codes.setdefault((move.card_id, move.old_code.upper()), []).append(move)

    def __bool__(self) -> bool:
        return bool(self.all)

    def dump(self) -> List[List[Any]]:
        return [list(astuple(m)) for m in self.all]

    @classmethod
    def load(cls, rows: Iterable[List[Any]]) -> "Moves":
        return cls(Move(*row) for row in rows)

    def by_id(self, card_id: Any, variant_id: Any) -> Optional[Move]:
        try:
            return self._ids.get((int(card_id), variant_id))
        except (TypeError, ValueError):
            return None

    def by_code(self, card_id: Any, code: str, rarity: Optional[str]) -> Optional[Move]:
        try:
            found = self._codes.get((int(card_id), code.upper()), [])
        except (TypeError, ValueError):
            return None
        found = [m for m in found if not rarity or m.old_rarity.lower() == rarity.lower()]
        return found[0] if len({(m.set_code, m.home, rarity and m.rarity) for m in found}) == 1 else None

    def by_link(self, key: str) -> Optional[str]:
        """The new key of a product link (``CardRef.key``). It names card, code, rarity and perhaps picture, no inner id."""
        try:
            card_id, code, rarity, image = key.removeprefix("card:").split("|")
        except ValueError:
            return None  # a sealed product
        new = {(str(m.home), m.set_code.upper(), rarities.key(m.rarity), str(m.new_image or "") if m.to_card and image else image) for m in self.all
               if (str(m.card_id), m.old_code.upper(), rarities.key(m.old_rarity)) == (card_id, code, rarity)} - {(card_id, code, rarity, image)}
        return f"card:{'|'.join(new.pop())}" if len(new) == 1 else None

    def without(self, printings: Container[Tuple[Any, Any]]) -> "Moves":
        return Moves((m for m in self.all if (m.card_id, m.old_id) not in printings), self.undoes, self.repair)

    def backwards(self, at: str) -> "Moves":
        """What an undo of the repair, which ran ``at``, does. Where several printings became one, only the record can say
        which it was (:func:`names_before`)."""
        return Moves((m.back() for m in self.all), at, self)

    def sure(self) -> "Moves":
        """Without those of which nobody can say which printing it was."""
        came = Counter((m.card_id, m.old_id) for m in self.all)
        return Moves((m for m in self.all if came[m.card_id, m.old_id] == 1), self.undoes, self.repair)

    def _values(self, node: Mapping[str, Any], card_id: Any) -> Dict[str, Any]:
        """The fields of one object that are different now."""
        move, new = _of(self.by_id(card_id, node.get("variant_id")), node), {}
        if move is None and ("card_id" in node or "read" in node) and not node.get("variant_id") and "key" not in node and node.get("set_code"):
            move = self.by_code(card_id, str(node["set_code"]), node.get("rarity"))  # a scan nobody has decided yet
        if move is not None:
            new = {"variant_id": move.new_id if node.get("variant_id") else node.get("variant_id"),
                   "set_code": move.set_code, "rarity": move.rarity, "set_rarity": move.rarity}
            if move.to_card:
                new["card_id"] = str(move.to_card) if isinstance(node.get("card_id"), str) else move.to_card
                new.update({name: move.new_image for name in ("image_id", "card_image_id") if node.get(name) == move.old_image})
        key = node.get("key")
        if isinstance(key, str) and "/" in key and (item := _of(self.by_id(*key.split("/", 1)), node)):
            new["key"] = f"{item.home}/{item.new_id}"
            label, info = node.get("label"), node.get("info") if isinstance(node.get("info"), dict) else {}
            named = next((c for c in (info.get("set_code"), item.old_code) if c and isinstance(label, str) and label.endswith(c)), None)
            if named:
                new["label"] = label[:len(label) - len(named)] + item.set_code
        return {name: value for name, value in new.items() if node.get(name) and node[name] != value}

    def apply(self, node: Any, places: Optional[List[Place]] = None, card_id: Any = None, at: Tuple[Any, ...] = ()) -> bool:
        """Change every name in a JSON value in place; ``places`` gets what was there before."""
        changed = False
        if isinstance(node, list):
            for number, item in enumerate(node):
                step = {"id": item["id"]} if isinstance(item, dict) and item.get("id") else number
                changed |= self.apply(item, places, card_id, (*at, step))
        elif isinstance(node, dict):
            card_id = node.get("card_id", card_id)
            new = self._values(node, card_id)
            if new:
                if places is not None:
                    places.append({"at": list(at), "old": {name: node[name] for name in new}, "new": new})
                node.update(new)
                changed = True
            for name, item in node.items():
                changed |= self.apply(item, places, card_id, (*at, name))
        return changed


def _named(record: Any) -> Iterator[Tuple[Tuple[str, str], str, str, int]]:
    """``(card id, variant id), code, rarity, copies`` of each card in a record of the ledger, always in the same order."""
    todo = [record]
    while todo:
        node = todo.pop()
        if isinstance(node, dict):
            item = node.get("item")
            if isinstance(item, dict) and item.get("kind") == "card":
                card_id, _, variant_id = str(item.get("key")).partition("/")
                info = item.get("info") or {}
                yield (card_id, variant_id), info.get("set_code") or "", info.get("rarity") or "", int(node.get("quantity", 1))
            todo.extend(node.values())
        elif isinstance(node, list):
            todo.extend(node)


def printings(record: Any) -> Dict[Tuple[str, str], int]:
    """``{(card id, variant id): copies}`` that a record of the ledger names."""
    out: Dict[Tuple[str, str], int] = Counter()
    for printing, _, _, copies in _named(record):
        out[printing] += copies
    return out


def names_before(record: Any, undone: Iterable[Moves], value_at: Callable[[str], Any]) -> Optional[Moves]:
    """How the names in a record go back that catalog repairs gave it which were taken back since (``undone``).
    ``value_at``: what the record said at a time, None if it is newer. Nothing is guessed: the answer is None if the
    record is newer than such a repair, if its cards were changed since, or if several of its printings had become one."""
    touched, repairs = set(printings(record)), []
    for moves in sorted(undone, key=lambda one: datetime.fromisoformat(str(one.undoes)), reverse=True):
        if touched & {(str(m.card_id), m.old_id) for m in moves.all}:
            repairs.insert(0, moves)
            touched |= {(str(m.home), m.new_id) for m in moves.all}
    if not repairs:
        return Moves(())
    earlier = value_at(str(repairs[0].undoes))
    if earlier is None:
        return None
    renamed = copy.deepcopy(earlier)
    for moves in repairs:
        assert moves.repair is not None
        moves.repair.apply(renamed)
    names = {name for moves in repairs for m in moves.all for name in ((str(m.card_id), m.old_id), (str(m.home), m.new_id))}
    images = {name: image for moves in repairs for m in moves.all if m.to_card for name, image in (
        ((str(m.card_id), m.old_id), m.old_image), ((str(m.home), m.new_id), m.new_image))}

    def copies(value: Any) -> Dict[Any, int]:
        out: Dict[Any, int] = Counter()
        for name, code, rarity, count in _named(value):
            if name in names:
                out[name, code, rarity] += count
        return out

    if copies(renamed) != copies(record):
        return None
    came: Dict[Tuple[str, str], Dict[Any, Any]] = {}
    for (old, old_code, old_rarity, _), (new, code, rarity, _) in zip(_named(earlier), _named(renamed)):
        came.setdefault(new, {})[old, old_code, old_rarity] = (code, rarity)
    back = []
    for new, sources in came.items():
        for (old, old_code, old_rarity), (code, rarity) in sources.items():
            if (old, old_code, old_rarity) != (new, code, rarity):
                if len(sources) > 1:
                    return None
                back.append(Move(int(new[0]), new[1], old[1], old_code, old_rarity, code, rarity, to_card=int(old[0]) if old[0] != new[0] else None,
                                 old_image=images.get(new), new_image=images.get(old)))
    return Moves(back)


def _of(move: Optional[Move], node: Mapping[str, Any]) -> Optional[Move]:
    """What names this inner id follows, whatever code is written beside it. It stays only if that is the code or rarity
    of another stack with the same inner id."""
    if move is None or not move.others:
        return move
    named = {**node, **node["info"]} if isinstance(node.get("info"), dict) else node
    code, rarity = str(named.get("set_code") or "").upper(), rarities.key(named.get("rarity") or named.get("set_rarity"))
    if not rarity and code == move.old_code.upper():
        return move
    return None if any(code == other[0] and rarity in ("", other[1]) for other in move.others) else move


def put_back(document: Any, places: Iterable[Place]) -> bool:
    """Only where it still says what the repair wrote."""
    changed = False
    for place in places:
        node = document
        for step in place["at"]:
            if isinstance(step, dict):
                node = next((item for item in node if isinstance(item, dict) and item.get("id") == step["id"]), None) if isinstance(node, list) else None
            elif isinstance(step, int):
                node = node[step] if isinstance(node, list) and step < len(node) else None
            else:
                node = node.get(step) if isinstance(node, dict) else None
        if isinstance(node, dict) and all(node.get(name) == value for name, value in place["new"].items()):
            node.update(place["old"])
            changed = True
    return changed


# the scans that wait ------------------------------------------------------------------------

NAMES = ("card_id", "set_code", "rarity", "image_id", "variant_id")  # of a line: they go back together or not at all


def scan_lines(session: Mapping[str, Any]) -> Iterator[Tuple[Tuple[Any, ...], Dict[str, Any]]]:
    """Every line in the stored scan session with the way to it, also those that only Undo brings back."""
    for name in ("items", "hidden"):
        yield from (((name, i), line) for i, line in (session.get(name) or {}).items())
    for step in session.get("undo") or ():
        for name in ("before", "saved_from"):
            yield from ((("undo", {"id": step["id"]}, name, i), line) for i, line in (step.get(name) or {}).items() if line)


def _printing_of(line: Mapping[str, Any]) -> Optional[Tuple[Any, ...]]:
    """None if it is not certain which one it is."""
    if line.get("state") in ("ready", "saved", "removed") or {"printing", "rarity"} <= set(line.get("certain") or ()):
        return line.get("card_id"), str(line.get("set_code")).casefold(), str(line.get("rarity")).casefold()
    return None


def _read_follows(line: Dict[str, Any], old: Mapping[str, Any], moves: Moves) -> None:
    """What the scanner thought possible, codes and rarities each in a list of their own; a suggestion is not there twice."""
    codes = [code for code in (old.get("set_code"), *(old.get("codes") or ())) if code]
    for name in ("codes", "likely"):
        if line.get(name):
            values = [move.set_code if name == "codes" and (move := moves.by_code(old.get("card_id"), value, None)) else value for value in line[name]]
            line[name] = [value for at, value in enumerate(values) if value not in values[:at]]
    if line.get("rarities"):
        found = [next((move.rarity for code in codes if (move := moves.by_code(old.get("card_id"), code, rarity))), rarity) for rarity in line["rarities"]]
        line["rarities"] = list(dict.fromkeys(found))


def scans_follow(session: Dict[str, Any], moves: Moves, by: str, places: List[Place]) -> bool:
    """Every line remembers what ``by`` changed on it (``corrected``) and takes that along wherever it goes: into a step
    that Undo takes back, and out of it. So the correction can be undone wherever the line is then. ``apart``: lines that
    had another printing until now. They were two cards, and stay two."""
    lines = [(way, line, copy.deepcopy(line)) for way, line in scan_lines(session)]
    found: List[Place] = []
    changed = moves.apply(session, found)
    ways = [list(way) for way, *_ in lines]
    places += [{**place, "line": True} if any(place["at"][:len(way)] == way for way in ways) else place for place in found]
    was: Dict[str, set] = {}
    now: Dict[str, set] = {}
    for _, line, old in lines:
        _read_follows(line, old, moves)
        for one, printings_ in ((old, was), (line, now)):
            if printing := _printing_of(one):
                printings_.setdefault(line["id"], set()).add(printing)
    for _, line, old in lines:
        new = {name: value for name, value in line.items() if value != old.get(name)}
        if not new:
            continue
        if not new.keys().isdisjoint(NAMES):  # all of them, so that a line which is completed later keeps the printing of now
            new.update({name: line[name] for name in NAMES if name in line})
        mine, marks = line["id"], line.get("corrected") or {}
        apart = [other for other, there in now.items() if other != mine and there & now.get(mine, set()) and not was[other] & was.get(mine, set())]
        known = json.loads(marks.get(by) or "{}")  # begun before a crash
        mark = {"old": {**{name: old.get(name) for name in new}, **known.get("old", {})}, "new": {**known.get("new", {}), **new},
                "apart": sorted({*apart, *known.get("apart", ())})}
        line["corrected"] = {**marks, by: json.dumps(mark, ensure_ascii=False)}  # as text: a later correction must not change it
        changed = True
    return changed


def line_stays(line: Dict[str, Any], stay: Iterable[Sequence[Any]]) -> bool:
    """A line whose copy comes back into the collection under the name it had before a correction: it takes that name back
    too, and says so, so the next repair corrects both. True if the line changed."""
    kept = {tuple(key) for key in stay}
    changed = False
    for by, text in list((line.get("corrected") or {}).items()):
        old = json.loads(text)["old"]
        if "variant_id" in old and (old.get("card_id", line.get("card_id")), old["variant_id"]) in kept:
            changed = scans_back({"items": {line["id"]: line}}, (), by) or changed
    return changed


def scans_back(session: Dict[str, Any], places: Iterable[Place], by: str) -> bool:
    """Only where it still says what the correction wrote."""
    changed = False
    for _, line in scan_lines(session):
        if by not in (line.get("corrected") or {}):
            continue
        mark = json.loads(line["corrected"].pop(by))
        old, new, changed = mark["old"], mark["new"], True
        for group in (set(NAMES) & set(new), *({name} for name in new if name not in NAMES)):
            if all(line.get(name) == new[name] for name in group):
                line.update({name: old[name] for name in group})
    return put_back(session, [place for place in places if not place.get("line")]) or changed


def kept_steps_follow(steps: Iterable[Mapping[str, Any]], moves: Moves, by: str, stay: Container[Tuple[Any, Any]] = ()) -> None:
    """What an operation kept for its undo, with the names of now. ``by``: the correction that ``moves`` do or take back. A
    scanned line says itself what was corrected on it: one that was read rightly has nothing to go back to. ``stay``:
    printings that keep their name."""
    moves = moves.without(stay).sure()
    for step in steps:
        data = step["data"]
        if stay and "item_ids" in data and isinstance(data.get("fields"), dict):  # a scanned card that was taken out comes back
            data["stay"] = sorted(map(list, stay), key=str)
        fields = [data["fields"]] if isinstance(data.get("fields"), dict) else []
        found = [line for line in (*(data.get("items") or ()), *fields) if isinstance(line, dict) and "corrected" in line]
        if not found:  # no scans, or from an older version
            moves.apply(step)
            continue
        lines = {line.get("id", ""): line for line in found if (line.get("card_id"), line.get("variant_id")) not in stay}
        for name, line in lines.items():
            line["id"] = name
        scans_back({"items": lines}, (), by) if moves.undoes else scans_follow({"items": lines}, moves, by, [])
        lines.get("", {}).pop("id", None)


def chosen_now(corrected: Mapping[str, str]) -> Dict[str, str]:
    """``corrected`` of a line whose printing a person has chosen: no undo of a correction takes that back."""
    out = {}
    for by, text in corrected.items():
        mark = json.loads(text)
        out[by] = json.dumps({**mark, **{side: {name: value for name, value in mark[side].items() if name not in NAMES} for side in ("old", "new")}}, ensure_ascii=False)
    return out


def scans_by(operation_id: str) -> str:
    """The name of a correction in ``corrected``: the file that keeps what it changed."""
    return f"moved-{operation_id}.json"


def told_apart(one: Mapping[str, str], one_id: str, other: Mapping[str, str], other_id: str) -> bool:
    """Two lines, by their ``corrected`` and ids, that have the same printing only since a correction."""
    return any(there in json.loads(mark)["apart"] for marks, there in ((one, other_id), (other, one_id)) for mark in marks.values())


# the ledger --------------------------------------------------------------------------------


def _bare(node: Any, card: bool = False) -> Any:
    """A record without the names of printings: what must be the same before and after. ``card``: also without the card,
    for copies that were stored with the wrong one."""
    if isinstance(node, dict):
        return {k: _bare(v, card) for k, v in node.items() if k not in ("variant_id", "set_code", "rarity", "key", "label", "revision",
                                                                            *(("card_id", "image_id", "card_image_id") if card else ()))}
    return [_bare(item, card) for item in node] if isinstance(node, list) else node


def ledger_changes(ledger: LedgerService, moves: Moves) -> Dict[Tuple[str, str], Dict[str, Any]]:
    """The records of the ledger that name one of these printings, as they will be. Raises if the ledger is damaged,
    or if its figures would not add up."""
    if not moves:
        return {}
    book = ledger.book()  # raises at a damaged line
    changes: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for key, record in ledger.journal.records.items():
        new = copy.deepcopy(record)
        if moves.apply(new):
            if any(move.to_card and move.new_id in str(new) for move in moves.all):
                same = _bare(new, card=True) == _bare(record, card=True)
            else:
                same = _bare(new) == _bare(record)
            if not same:
                raise ValueError(f"the ledger entry {key[1]} would change in more than the name of its card")
            if isinstance(new.get("revision"), int):
                new["revision"] += 1  # a page that is open notices
            changes[key] = new
    if changes:
        draft = Draft(ledger)
        draft.changes.update(changes)
        after = draft.book()
        if {i: (lot.quantity, lot.cost, lot.remaining, lot.remaining_cost) for i, lot in after.lots.items()} != {
                i: (lot.quantity, lot.cost, lot.remaining, lot.remaining_cost) for i, lot in book.lots.items()}:
            raise ValueError("the purchases would not add up any more")
    return changes


def ledger_entry(ledger: LedgerService, changes: Mapping[Tuple[str, str], Dict[str, Any]], name: str) -> Callable[[str], Outcome]:
    def change(draft: Draft) -> Dict[str, Any]:
        draft.changes.update(changes)
        return {}

    return lambda key: ledger.run(name, change, summary=f"{name}: {len(changes)} entries follow their corrected cards", request_id=key)


# files -------------------------------------------------------------------------------------


def holds_drafts() -> bool:
    """Whether this thread is inside ``drafts_lock``."""
    return getattr(_held, "drafts", False)


@contextmanager
def drafts_lock(data_dir: str) -> Iterator[None]:
    """No import draft is written meanwhile. Taken before the lock of a collection."""
    folder = os.path.join(data_dir, "imports")
    if not os.path.isdir(folder) or holds_drafts():
        yield
        return
    path = os.path.join(folder, ".lock")
    with lock_for(path), process_lock(path):
        _held.drafts = True
        try:
            yield
        finally:
            _held.drafts = False


def record_files(data_dir: str) -> List[str]:
    """The files besides the collections and the ledger that name printings."""
    imports = os.path.join(data_dir, "imports")
    drafts = [os.path.join(imports, name, "draft.json") for name in sorted(os.listdir(imports))
              if _DRAFT.match(name)] if os.path.isdir(imports) else []
    return [path for path in (os.path.join(data_dir, "purchases", "purchases.json"), os.path.join(data_dir, "review_queue.json"),
                              os.path.join(data_dir, "scans", "scans_temp.json"),
                              os.path.join(data_dir, "scans", "session.json"), *drafts) if os.path.exists(path)]


def _edit(data_dir: str, path: str, edit: Callable[[Any], bool], before_write: Callable[[], None] = lambda: None) -> None:
    """Change one file under the lock of the code that owns it."""
    from src.services import purchases_service, review_queue, scan_session

    name = os.path.relpath(path, data_dir).replace(os.sep, "/")
    if name == "review_queue.json":
        review_queue.edit_everywhere(path, edit, before_write)
        return
    orders = name == "purchases/purchases.json"
    session = scan_session.open_sessions.get(os.path.abspath(path))
    with drafts_lock(data_dir) if name.startswith("imports/") else session.lock if session else lock_for(path):
        if session and session.rename_printings(edit, before_write):  # or its next save would bring the old names back
            return
        try:
            with open(path, encoding="utf-8") as handle:
                document = json.load(handle)
        except FileNotFoundError:
            return
        except ValueError:
            logger.error("%s cannot be read, so its cards keep their old names", name)
            return
        marks = purchases_service.fingerprinted(document) if orders else ()
        if not edit(document):
            return
        if orders:
            purchases_service.renew_fingerprints(document, marks)
        if isinstance(document, dict) and isinstance(document.get("revision"), int):
            document["revision"] += 1
        before_write()
        mode = os.stat(path).st_mode & 0o777
        os.close(os.open(f"{path}.part", os.O_WRONLY | os.O_CREAT, mode))
        write_atomic(path, json.dumps(document, ensure_ascii=False, indent=1 if orders else None).encode("utf-8"))


def _prices(data_dir: str) -> Any:
    from src.services import price_history as prices

    path = os.path.join(data_dir, "prices", os.path.basename(prices.STORE_PATH))
    if os.path.abspath(path) == os.path.abspath(prices.price_history.path):
        return prices.price_history
    return prices.PriceHistoryStore(path, *(os.path.join(data_dir, "prices", os.path.basename(p)) for p in (
        prices.LEGACY_DAILY_PATH, prices.LEGACY_OFFERS_PATH)))


def _has_prices(store: Any) -> bool:
    return any(map(os.path.exists, (store.path, store.legacy_daily_path, store.legacy_offers_path)))


def _edit_links(data_dir: str, edit: Callable[[Dict[str, Any]], bool]) -> None:
    path = os.path.join(data_dir, "prices", "recorded_links.json")
    with lock_for(path):
        try:
            document = read_original(path)
        except Unreadable as exc:
            logger.error("The stated product links keep the old names of their cards: %s", exc)
            return
        if document and edit(document.get("links") or {}):
            write_json(path, document)


def _carried(link: Mapping[str, Any], key: str, new_key: str, item: Optional[str]) -> Dict[str, Any]:
    """The link under its new name. If that is another rarity or card, nobody said it about this one: marked ``moved``, it
    counts for this printing alone (:mod:`market_values`)."""
    def what(name: str) -> Tuple[Any, ...]:
        card_id, _, rarity, _ = name.split("|")
        return card_id, rarities.find(rarity) or rarity

    return {**link, "item": item, **({"moved": True} if what(key) != what(new_key) else {})}


def _links_follow(links: Dict[str, Any], moves: Moves, remember: Callable[[Dict[str, Any]], None]) -> bool:
    """A link that somebody stated for the new name counts; the one of the old name is then only kept for the undo."""
    stated, kept = set(links), {}
    for key in sorted(stated, reverse=True):  # with a picture before the one for any picture
        new_key = moves.by_link(key)
        if new_key is None:
            continue
        link = links.pop(key)
        there = new_key in links or f"{new_key.rpartition('|')[0]}|" in stated
        kept[key] = {"link": link, "to": None if there else new_key}
        if not there:
            card_id, _, variant_id = str(link.get("item") or "").removeprefix("card:").partition("/")
            move = moves.by_id(card_id, variant_id)
            links[new_key] = _carried(link, key, new_key, f"card:{move.home}/{move.new_id}" if move else link.get("item"))
    if kept:
        remember(kept)
    return bool(kept)


def _links_back(links: Dict[str, Any], kept: Mapping[str, Any]) -> bool:
    """A link that was stated again since goes along with its card; one that was taken back since stays away."""
    changed = False
    for key, old in kept.items():
        if key in links or (old["to"] and old["to"] not in links):
            continue
        link = links.pop(old["to"]) if old["to"] else old["link"]
        is_same = all(link.get(name) == old["link"].get(name) for name in {*link, *old["link"]} - {"item", "moved"})
        links[key] = old["link"] if is_same else _carried(link, old["to"], key, old["link"].get("item"))
        changed = True
    return changed


def files_follow(data_dir: str, moves: Moves, kept_at: str, links_only: bool = False) -> None:
    """Safe to repeat. What each file said is saved in ``kept_at`` before the file is written. ``links_only``: for
    printings without copies; the other files find them by their inner id, which stays."""
    if not moves:
        return
    kept: Dict[str, Any] = {"files": {}, "prices": {}, "links": {}, **(read_json(kept_at) or {})}
    for path in record_files(data_dir) if not links_only else ():
        name = os.path.relpath(path, data_dir)
        places: List[Place] = []
        known = kept["files"].get(name, [])

        def save(name: str = name, places: List[Place] = places, known: List[Place] = known) -> None:
            kept["files"][name] = known + [place for place in places if place not in known]
            write_json(kept_at, kept, compact=True)

        if name == _SESSION:
            _edit(data_dir, path, lambda document, places=places: scans_follow(document, moves, os.path.basename(kept_at), places), save)
        else:
            _edit(data_dir, path, lambda document, places=places: moves.apply(document, places), save)
    store = _prices(data_dir)
    if not links_only and _has_prices(store):
        def remember(series: Dict[str, Any]) -> None:
            kept["prices"].update(series)
            write_json(kept_at, kept, compact=True)

        store.follow_printings(moves.by_id, remember)

    def remember_links(links: Dict[str, Any]) -> None:
        kept["links"].update(links)
        write_json(kept_at, kept, compact=True)

    _edit_links(data_dir, lambda links: _links_follow(links, moves, remember_links))
    if kept["files"] or kept["prices"] or kept["links"]:
        audit.record("catalog", "repair", "update", summary="Imports, scans and prices follow their corrected cards",
                     metadata={"files": sorted(kept["files"]), "price_series": len(kept["prices"]), "product_links": kept["links"]})


def files_back(data_dir: str, kept_at: str, without: Container[str] = ()) -> None:
    """Safe to repeat. What was changed since stays. ``without``: cards whose product links keep their new names."""
    kept = {"files": {}, "prices": {}, "links": {}, **(read_json(kept_at) or {})}
    # Always the scans too: a line that was being read, or came back since with the undo of its saving, was not there yet.
    for name, places in {_SESSION: [], **kept["files"]}.items():
        _edit(data_dir, os.path.join(data_dir, name), lambda document, name=name, places=places: (
            scans_back(document, places, os.path.basename(kept_at)) if name == _SESSION else put_back(document, places)))
    if kept["prices"]:
        _prices(data_dir).printings_back(kept["prices"])
    links = {key: link for key, link in (kept.get("links") or {}).items() if key.removeprefix("card:").partition("|")[0] not in without}
    if not (links or kept["files"] or kept["prices"]):
        return
    if links:
        _edit_links(data_dir, lambda stated: _links_back(stated, links))
    audit.record("catalog", "repair", "undo", summary="Imports, scans and prices have the names from before the repair",
                 metadata={"files": sorted(kept["files"]), "price_series": len(kept["prices"]), "product_links": sorted(links)})


__all__ = ["NAMES", "Move", "Moves", "chosen_now", "drafts_lock", "files_back", "files_follow", "holds_drafts", "kept_steps_follow", "ledger_changes", "ledger_entry", "line_stays", "names_before", "printings", "put_back", "scan_lines", "scans_back", "scans_by", "scans_follow", "told_apart"]
