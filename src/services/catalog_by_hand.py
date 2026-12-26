"""What a person entered or changed by hand, as far as the histories say. The catalog repair does not write over it, but for
the one case in ``catalog_faults.all_against``.

A printing counts as entered by hand if

* somebody added or changed it in the card database (history of the cards),
* somebody added it to a collection or corrected a copy to it (changelog of the collection), or
* somebody chose it for a scanned card instead of what the scanner had found.

Copies that a scan or an import brought in, and moves between storages, are no entries by hand: nobody chose the printing.
"""

from __future__ import annotations

import os
from collections import Counter
from typing import Any, Dict, Iterable, Iterator, List, Mapping, Optional, Set, Tuple

from src.core import rarities
from src.core.audit import audit
from src.services.sources import parse_iso

Printing = Tuple[int, str, str]  # card, set code, rarity, spelled as :func:`printing` does
# Groups of the history that write what a source or an import says, also if a person started them.
AUTOMATIC = {"Catalog repair", "Undo catalog repair", "Merge duplicate passcodes", "Undo duplicate passcode merge", "Card database refresh",
             "Automatic catalog update", "Undo automatic catalog update", "Add missing card variants"}
# Operations that bring copies in or move them, but in which nobody chooses a printing.
OPERATIONS = {"Catalog repair", "undo", "import", "import dates", "Save scanned cards", "scan card", "tick contents", "take out scan",
              "keep storage", "convert storage"}
OLD_BATCHES = ("Batch Add from Scan", "Imported ", "Catalog repair")  # from before there were operations
TYPED_SET = "Custom Set"  # what older versions stored as the set of a code that somebody had typed
OLD_SCANS = "scan_temp"  # changelog of the older scan page
MOMENT = 60  # seconds in which one printing took the place of another on the older scan page


def printing(card_id: Any, set_code: Any, rarity: Any) -> Optional[Printing]:
    """None if one of them is missing."""
    if not (card_id and set_code and rarity):
        return None
    found = rarities.find(rarity)
    return int(card_id), str(set_code).strip().upper(), (found.name if found else str(rarity)).lower()


def _of(data: Any, rarity: str = "rarity") -> Optional[Printing]:
    return printing(data.get("card_id"), data.get("set_code"), data.get(rarity)) if isinstance(data, dict) else None


class ByHand:
    def __init__(self) -> None:
        self.printings: Dict[Printing, float] = {}  # with the last time that somebody entered it, 0 if it is not known
        self.fields: Set[Tuple[str, int, str]] = set()  # language, card, name of the value
        self.languages: Set[Tuple[int, str, str]] = set()  # card, set code, language that somebody chose instead of another

    def read(self, changelog: Any, collections: Iterable[str], operations: Iterable[Mapping[str, Any]]) -> "ByHand":
        self._history()
        names = {one["id"]: one.get("name") for one in operations}
        for filename in collections:
            self._collection(_entries(changelog, filename), names)
        self._old_scans(_entries(changelog, OLD_SCANS))
        return self

    def entered(self, printings: Iterable[Optional[Printing]], at: float = 0.0) -> None:
        for one in printings:
            if one:
                self.printings[one] = max(at, self.printings.get(one, 0.0))

    def _spoke(self, old: Any, new: Any) -> None:
        """Both are data of a copy. What a new copy starts with was not chosen, a change was."""
        if isinstance(old, dict) and isinstance(new, dict) and old.get("language") and new.get("language") not in (None, old["language"]) \
                and str(new.get("card_id") or "").isdigit() and new.get("set_code"):
            self.languages.add((int(new["card_id"]), str(new["set_code"]).strip().upper(), new["language"]))

    def insists(self, one: Optional[Printing], at: Optional[str]) -> bool:
        """Whether somebody entered it again after it was corrected at that time."""
        when = parse_iso(at)
        return one in self.printings and when is not None and self.printings[one] > when.timestamp() + 1  # it is in whole seconds

    def _history(self) -> None:
        for entry in audit.iter_entries():
            if (entry.get("actor") or {}).get("kind") == "system" or entry.get("operation") in AUTOMATIC | OPERATIONS \
                    or entry.get("source") == "import":
                continue
            before, after = entry.get("before") or {}, entry.get("after") or {}
            when = parse_iso(entry.get("timestamp"))
            at = when.timestamp() if when else 0.0
            if entry.get("entity_type") == "scan_session" and entry.get("action") == "change":
                for scan, item in after.items():
                    self._spoke(before.get(scan), item)
                self.entered((_of(item) for scan, item in after.items() if before.get(scan) and _of(before[scan]) != _of(item)), at)
            elif entry.get("entity_type") == "card" and str(entry.get("entity_id")).isdigit():
                self._card(int(entry["entity_id"]), (entry.get("metadata") or {}).get("language") or "en", before, after, at)

    def _card(self, card_id: int, language: str, before: Mapping[str, Any], after: Mapping[str, Any], at: float) -> None:
        self.fields |= {(language, card_id, name) for name in after}

        def rows(card: Mapping[str, Any]) -> Dict[Any, Optional[Printing]]:
            sets = card.get("card_sets") or {}  # a list for a card that is new
            return {vid: _of({**row, "card_id": card_id}, "set_rarity") for vid, row in (sets.items() if isinstance(sets, dict) else enumerate(sets))}

        was = rows(before)
        self.entered((now for vid, now in rows(after).items() if now != was.get(vid)), at)

    def _collection(self, entries: Iterable[Mapping[str, Any]], operations: Mapping[str, Any]) -> None:
        for entry in entries:
            operation = entry.get("operation_id")
            if operations.get(operation) in OPERATIONS or not operation and str(entry.get("description") or "").startswith(OLD_BATCHES):
                continue
            more: Dict[Printing, int] = Counter()  # a move takes away as many as it adds
            gone: Dict[Optional[Printing], Any] = {}
            changes = entry.get("changes") or [entry]
            for change in changes:
                self._spoke(change.get("old_data"), change.get("card_data"))
                if change.get("action") == "REMOVE":
                    gone[_of(change.get("card_data"))] = change["card_data"]
            for change in changes:
                if change.get("action") == "ADD" and _of(change.get("card_data")):
                    self._spoke(gone.get(_of(change["card_data"])), change["card_data"])
                which, sign = _of(change.get("card_data")), {"ADD": 1, "REMOVE": -1}.get(change.get("action"))
                if which and sign:
                    more[which] += sign * int(change.get("quantity") or 0)
            self.entered((which for which, count in more.items() if count > 0), float(entry.get("timestamp") or 0))

    def _old_scans(self, entries: Iterable[Mapping[str, Any]]) -> None:
        """One printing of a card was taken out and another one put in, or the other way round: that was a person."""
        last: Dict[int, List[Tuple[float, str, Printing]]] = {}
        copies: Dict[Printing, Tuple[float, str, Any]] = {}
        for entry in entries:
            for change in entry.get("changes") or [entry]:
                self._spoke(change.get("old_data"), change.get("card_data"))
            which, action, at = _of(entry.get("card_data")), entry.get("action"), float(entry.get("timestamp") or 0)
            if which is None or action not in ("ADD", "REMOVE"):
                continue
            before = copies.get(which)
            if before and before[1] != action and at - before[0] <= MOMENT:
                self._spoke(*((before[2], entry["card_data"]) if action == "ADD" else (entry["card_data"], before[2])))
            copies[which] = at, action, entry["card_data"]
            recent = [one for one in last.get(which[0], ()) if at - one[0] <= MOMENT]
            self.entered((which if action == "ADD" else there for _, other, there in recent if other != action and there != which), at)
            last[which[0]] = [*recent, (at, action, which)]


def _entries(changelog: Any, name: str) -> Iterator[Mapping[str, Any]]:
    """The changes that still count. A file that cannot be read is an error: nobody would know what was entered by hand."""
    path = os.path.join(changelog.data_dir, f"{os.path.basename(name)}.log")
    if os.path.exists(path):
        with open(path, "rb"):
            pass
        yield from changelog.load_history(name)


__all__ = ["ByHand", "Printing", "TYPED_SET", "printing"]
