"""Set registry: every set has a real id, also when several sets share a prefix.

``data/db/sets.json`` is keyed by prefix, so it can hold one set per prefix only (``LOB`` stands for the
2002 set *and* its 25th Anniversary Edition). The registry ``data/db/set_catalog.json`` keeps all of them::

    {"schema_version": 1,
     "sets": {"LOB~legend-of-blue-eyes-white-dragon": {
         "id": "...", "name": "...", "code": "LOB", "image": "...", "date": "2002-03-08", "count": 126,
         "names": ["..."]}}}      # earlier names, so a renamed set keeps its id

``code`` is the prefix the source uses. Local prefix renames (overlay rules) are applied when the list is
read, never written here, so they survive a refresh (#589). ``sets.json`` stays the prefix index, built from
the registry; the largest set of a shared prefix answers a lookup by prefix alone.

An id is an opaque reference. It contains ``~``, which no set code has, so every function that takes a set
code also accepts an id.
"""

from __future__ import annotations

import html
import re
import unicodedata
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

SCHEMA_VERSION = 1
FILENAME = "set_catalog.json"
SEPARATOR = "~"


def slug(name: str) -> str:
    text = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-") or "set"


def name_key(name: Optional[str]) -> str:
    """YGOPRODeck writes "5D&apos;s", in its list of sets and with every printing."""
    return " ".join(html.unescape(name or "").split()).casefold()


def is_set_id(ref: Optional[str]) -> bool:
    return bool(ref) and SEPARATOR in ref


def prefix_of(ref: str) -> str:
    """The prefix of a set code, printing code or set id."""
    return (ref or "").split(SEPARATOR, 1)[0].split("-", 1)[0]


_KINDS = (("structure_deck", r"structure deck"), ("starter_deck", r"starter deck|starter set"), ("tin", r"\btins?\b"),
          ("special_edition", r"(special|deluxe|limited) edition"), ("tournament", r"tournament pack|champion pack|turbo pack|astral pack|ots"),
          ("promotion", r"promo"), ("booster", r"booster|\bpack\b"))


def kind_of(name: Optional[str]) -> Optional[str]:
    """Only what the name says; most main sets do not say anything."""
    return next((kind for kind, words in _KINDS if re.search(words, name or "", re.I)), None)


def _count(entry: Mapping[str, Any]) -> int:
    try:
        return int(entry.get("count") or 0)
    except (TypeError, ValueError):
        return 0


def new_id(code: str, name: str, taken: Iterable[str]) -> str:
    base = f"{code}{SEPARATOR}{slug(name)}"
    taken = set(taken)
    candidate, number = base, 2
    while candidate in taken:
        candidate, number = f"{base}-{number}", number + 1
    return candidate


def merge(registry: Mapping[str, Mapping[str, Any]], incoming: Sequence[Mapping[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """``registry`` updated with a downloaded set list. Ids never change and no set is dropped.

    A set is recognised by prefix and name (also an earlier name). A name nobody knows is taken for a rename
    only when the prefix and release date point at exactly one known set that the download no longer lists.
    """
    out = {sid: dict(entry) for sid, entry in registry.items()}
    by_name: Dict[Tuple[str, str], str] = {}
    for sid, entry in out.items():
        for name in [entry.get("name"), *(entry.get("names") or [])]:
            by_name.setdefault((entry.get("code"), name_key(name)), sid)
    incoming = [{**item, "name": html.unescape(item.get("name") or "")} for item in incoming]  # YGOPRODeck writes "5D&apos;s"
    listed = {(s.get("code"), name_key(s.get("name"))) for s in incoming}
    for item in incoming:
        code, name = item.get("code"), item.get("name")
        if not code or not name:
            continue
        sid = by_name.get((code, name_key(name)))
        if sid is None and item.get("date"):
            gone = [s for s, e in out.items() if e.get("code") == code and e.get("date") == item["date"]
                    and (code, name_key(e.get("name"))) not in listed]
            sid = gone[0] if len(gone) == 1 else None
        if sid is None:
            sid = new_id(code, name, out)
            out[sid] = {"id": sid, "code": code, "names": []}
        entry = out[sid]
        old_name = entry.get("name")
        if old_name and name_key(old_name) != name_key(name) and old_name not in entry.setdefault("names", []):
            entry["names"].append(old_name)
        entry["name"] = name
        for key in ("image", "date", "count"):
            if item.get(key) is not None or key not in entry:
                entry[key] = item.get(key)
        by_name[(code, name_key(name))] = sid
    return out


def from_prefix_index(index: Mapping[str, Any]) -> Dict[str, Dict[str, Any]]:
    """A first registry from an existing ``sets.json`` (one set per prefix)."""
    items = [{**entry, "code": entry.get("code") or prefix} for prefix, entry in index.items()
             if isinstance(entry, Mapping)]
    return merge({}, items)


def map_prefix(rules: Sequence[Mapping[str, Any]], prefix: str) -> str:
    """``prefix`` after the local rename rules. A deleted set keeps its entry in the list, as before."""
    current = prefix
    for rule in rules or ():
        if rule.get("op") == "rename" and rule.get("old") == current:
            current = rule["new"]
    return current


def _corrected(entry: Mapping[str, Any], rules: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
    """An entry with what somebody corrected about this set. Its earlier names stay known, so that printings find it."""
    out, code = {**entry, "names": list(entry.get("names") or [])}, entry["code"]
    for rule in rules:
        if rule.get("op") == "rename" and rule.get("old") == code:
            code = rule["new"]
        elif rule.get("op") == "edit" and rule.get("prefix") == code and (
                rule.get("id") == entry.get("id") if rule.get("id") else name_key(rule["name"]) == name_key(out.get("name"))):
            out["names"] += [name for name in (out.get("name"), rule["name"]) if "name" in rule["data"] and name and name not in out["names"]]
            out.update(rule["data"])
            if "name" in rule["data"]:
                out["source_name"] = entry.get("name")
    return out


def view(registry: Mapping[str, Mapping[str, Any]], rules: Mapping[str, Sequence[Mapping[str, Any]]],
         languages: Sequence[str]) -> Tuple[List[Dict[str, Any]], Dict[str, Dict[str, Any]]]:
    """``(all sets, prefix index)`` with the local prefix renames of each card database and the corrections of single sets applied.

    A rename is made per card database language. The list shows the English prefix (or the first language's);
    the index answers for every prefix in use, so a set renamed in one language only is found by both.
    ``primary`` marks the set that answers for its prefix.
    """
    languages = list(languages) or ["en"]
    main = "en" if "en" in languages else languages[0]
    sets: List[Dict[str, Any]] = []
    index: Dict[str, Dict[str, Any]] = {}
    for entry in registry.values():
        codes = {lang: map_prefix(rules.get(lang) or (), entry["code"]) for lang in languages}
        shown = {**_corrected(entry, rules.get(main) or ()), "code": codes[main]}
        sets.append(shown)
        for code in dict.fromkeys([codes[main], *codes.values()]):
            current = index.get(code)
            if current is None or _count(shown) > _count(current):
                index[code] = shown if code == shown["code"] else {**shown, "code": code}
    for entry in sets:
        entry["primary"] = index[entry["code"]]["id"] == entry["id"]
    return sets, index


def index_document(index: Mapping[str, Mapping[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """The ``sets.json`` document: the shape older versions read, plus the id."""
    return {code: {key: entry.get(key) for key in ("name", "code", "image", "date", "count", "id")}
            for code, entry in index.items()}


def image_key(entry: Mapping[str, Any]) -> str:
    """What stands for a set in ``/media/sets``: the prefix for the primary set (as always), else the set id."""
    return entry["code"] if entry.get("primary", True) or not entry.get("id") else entry["id"]


def stem(name: Optional[str]) -> str:
    """A name to compare without what stands in brackets at its end, "(TCG)"."""
    return re.sub(r"\s*\([^()]*\)$", "", name_key(name))


def belongs_to(name: Optional[str], main_name: Optional[str]) -> bool:
    """Whether a set is a part of the main set of its code, so that the picture of that one stands for it: "Alpha Set:
    Special Edition" of "Alpha Set". "Alpha Volume 2" is no part of "Alpha Volume 1", although they share a code, and an
    anniversary edition is a product of its own."""
    main, whole = stem(main_name), name_key(name)
    return bool(main) and re.match(re.escape(main) + r"(?!\w)", whole) is not None and "anniversary" not in whole[len(main):]


class SetMatcher:
    """Which set of a shared prefix a printing belongs to: by set name, else the primary set."""

    def __init__(self, sets: Sequence[Mapping[str, Any]]):
        self.by_name: Dict[Tuple[str, str], str] = {}
        self.primary: Dict[str, str] = {}
        for entry in sets:
            code = str(entry.get("code") or "").upper()
            sid = entry.get("id") or code
            for name in [entry.get("name"), *(entry.get("names") or [])]:
                self.by_name.setdefault((code, name_key(name)), sid)
            if entry.get("primary", True):
                self.primary.setdefault(code, sid)

    def exact(self, set_code: Optional[str], set_name: Optional[str]) -> Optional[str]:
        """Only by its name; None if no set of this prefix is called so."""
        return self.by_name.get((prefix_of(set_code or "").upper(), name_key(set_name)))

    def set_id(self, set_code: Optional[str], set_name: Optional[str]) -> Optional[str]:
        return self.exact(set_code, set_name) or self.primary.get(prefix_of(set_code or "").upper())


def date_finder(registry: Mapping[str, Mapping[str, Any]]) -> Callable[[str, str], Optional[str]]:
    """``(set code, set name)`` -> the day the set came or comes out."""
    prefixes: Dict[str, List[str]] = {}
    dates: Dict[Tuple[str, str], str] = {}
    for entry in registry.values():
        code, day = str(entry.get("code") or "").upper(), entry.get("date")
        if day:
            prefixes.setdefault(code, []).append(day)
            for name in [entry.get("name"), *(entry.get("names") or [])]:
                dates[(code, name_key(name))] = day

    def find(set_code: str, set_name: str) -> Optional[str]:
        prefix = prefix_of(set_code).upper()
        # Without the set's own name, only a date that holds for every set with this prefix counts.
        return dates.get((prefix, name_key(set_name))) or max(prefixes.get(prefix) or [""]) or None

    return find
