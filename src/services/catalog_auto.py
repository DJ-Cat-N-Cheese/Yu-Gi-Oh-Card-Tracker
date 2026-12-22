"""Decides what an automatic update may change in the base card database (docs/Updates.md).

:func:`plan` is a pure function: base, sources and the owner's overlay in, a new base and three lists out:
what was changed, what the owner should look at, and what is only announced. The rules:

* Nothing is ever removed, and an existing printing keeps its id, code, rarity and artwork.
* A new printing needs a rarity the app knows, a release date that has passed, and no disagreement between the
  sources. The same goes for a new card, which needs at least one such printing.
* Texts follow the source only where the catalog still holds what the source said before. Names and stats also
  need Yugipedia's agreement. Everything else goes to the review list and is applied when Yugipedia agrees later.
* A printing that one source lists and the other does not know comes in with ``one_source``. A regional rarity that the
  English code does not have needs a complete list for that region.
* A new number with the name and a set code of a card the source dropped is a question, not a second card.
* A code with several artworks is a question: the sources say how many, not which picture belongs to it.
* What the owner added, edited or deleted is left alone.
"""

from __future__ import annotations

import hashlib
import re
from array import array
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from src.core import rarities
from src.core.utils import generate_variant_id
from src.services import catalog_printings
from src.services.catalog_base import Packed, Texts
from src.services.catalog_printings import CONFLICT, CardIndex, Known
from src.services.catalog_sets import name_key, prefix_of
from src.services.catalog_update import STAT_FIELDS, _eq, _proposed, normalize_rarity
from src.services.yugipedia_sets import ENGLISH_REGIONS, Row

RawCard = Dict[str, Any]
CARD_FIELDS = ("name", "type", "frameType", "desc", "typeline", "race", "atk", "def", "level", "scale", "linkval",
               "linkmarkers", "attribute", "archetype")


@dataclass
class Inputs:
    language: str
    base: Packed
    view: Packed
    overlay: Optional[Mapping[str, Any]]
    ygo: Packed  # the new YGOPRODeck download, parsed and dumped like the base
    previous: Packed  # the download before it
    coming: Sequence[Row]  # those that :func:`is_coming`
    yugipedia_cards: Mapping[int, Mapping[str, Any]]  # names and stats, where the reviewed update fetched them
    set_date: Callable[[str, str], Optional[str]]  # (set code, set name) -> release date
    today: str
    codes: Known  # :func:`facts`, shared by all languages
    decided: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)  # by id: changes the owner undid, dismissed or accepted
    waiting: Mapping[Tuple[int, str], Any] = field(default_factory=dict)  # (card, field) -> open value that only lacked Yugipedia's word
    complete: Callable[[str, str], bool] = lambda prefix, region: False  # whether Yugipedia's list of a set for a region has every number
    check: Callable[[], None] = lambda: None  # raises when the app stops


@dataclass
class Plan:
    base: Packed = field(default_factory=Packed)
    changes: List[Dict[str, Any]] = field(default_factory=list)
    review: List[Dict[str, Any]] = field(default_factory=list)
    announced: List[Dict[str, Any]] = field(default_factory=list)
    left_out: List[Dict[str, Any]] = field(default_factory=list)  # not taken over and not asked about, each with its reason
    doubts: Dict[str, Dict[str, Any]] = field(default_factory=dict)  # codes whose rarities are not all known
    prices: int = 0

    def counts(self) -> Dict[str, int]:
        kinds = Counter(c["kind"] for c in self.changes)
        return {"cards": kinds["card"], "printings": kinds["printing"], "fields": kinds["field"],
                "prices": self.prices, "review": len(self.review), "announced": len(self.announced)}


def _review_id(*parts: Any) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()[:16]


MANY = "many_changes"
SOURCE_NAMES = {"yugipedia": "Yugipedia", "ygoprodeck": "YGOPRODeck"}
UNCONFIRMED = "Yugipedia does not confirm the new value"
SAME_CARD_STOCK = {"common", "short print", "super short print"}  # sources differ on which commons are short prints


def news(new: RawCard, old: Optional[RawCard], keys: Sequence[str]) -> List[str]:
    """Fields in which a download differs from the one before it."""
    return [k for k in keys if old is not None and new.get(k) != old.get(k)] if new != old else []


def facts(cards: Iterable[RawCard], rows: Iterable[Row], today: str,
          keep: Callable[[Dict[str, Dict[str, Any]]], Any] = lambda _: None, wanted: Set[str] = frozenset()) -> Known:
    """What the sources say per set code. ``cards`` is the English download: Yugipedia rows use English names.
    ``keep`` gets everything, also regional codes, one set prefix after the other; the answer has the English codes
    and the regional ones in ``wanted``, those that a catalog holds."""
    index = CardIndex(cards)
    # Per set prefix the numbers of its rows, which wait as text for their set: YGOPRODeck's, Yugipedia's.
    waiting, of_prefix = Texts(), defaultdict(lambda: (array("Q"), array("Q")))

    def wait(code: str, source: int, row: List[Any]) -> None:
        of_prefix[prefix_of(code)][source].append(len(waiting))
        waiting.append(row)

    for card in cards:
        for s in card.get("card_sets") or []:
            rarity = normalize_rarity(s.get("set_rarity"))
            if s.get("set_code") and rarity:
                code = s["set_code"].strip().upper()
                wait(code, 0, [code, card["id"], rarity, s.get("set_name") or ""])
    for row in rows:
        if row.code:
            wait(row.code, 1, list(row))
    known = Known()
    for _, (ours, theirs) in sorted(of_prefix.items()):
        listed: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for code, card_id, rarity, set_name in map(waiting.__getitem__, ours):
            listed[code].append({"card_id": card_id, "rarity": rarity, "set_name": set_name})
        codes = catalog_printings.build(listed, [Row(*waiting[n]) for n in theirs], index, today)
        keep(codes)
        known.add(codes, wanted)
    return known


def is_coming(row: Row, today: str) -> bool:
    """Whether an English list has it as not out yet, or without a code or rarity."""
    return row.region in ENGLISH_REGIONS and (row.released > today if row.released else not row.code or not row.rarities)


_NOTHING = object()
REGIONAL_CODE = re.compile(r"([A-Z0-9]+)-(?:DE|FR|IT|SP|PT)([A-Z]*\d+)")


class _Planner:
    def __init__(self, inputs: Inputs):
        self.i = inputs
        self.result = Plan()
        self.doubled = {cid for cid, n in Counter(inputs.base.ids).items() if n > 1}
        self.view = inputs.view
        self.codes = {(s.get("set_code") or "").upper() for card in inputs.view for s in card.get("card_sets") or []}
        self.overlay_cards = (inputs.overlay or {}).get("cards") or {}

    # findings ------------------------------------------------------------

    def review(self, kind: str, card_id: int, name: str, reason: str, **extra: Any) -> None:
        shared = kind != "field" or extra["field"] not in ("name", "desc")  # the same question in every language
        self.result.review.append({"id": self._id(kind, card_id, extra), "kind": kind, "language": self.i.language,
                                   "group": self._id(kind, card_id, extra, "" if shared else self.i.language),
                                   "card_id": card_id, "name": name, "reason": reason, "seen": self.i.today, **extra})

    def change(self, kind: str, card_id: int, **extra: Any) -> bool:
        """Note a change; False when the owner has undone or dismissed exactly this one before."""
        change_id = self._id(kind, card_id, extra)
        if change_id in self.i.decided:
            return False
        self.result.changes.append({"id": change_id, "kind": kind, "card_id": card_id, **extra})
        return True

    def _id(self, kind: str, card_id: int, facts: Mapping[str, Any], language: Optional[str] = None) -> str:
        return _review_id(self.i.language if language is None else language, kind, card_id,
                          *(facts.get(k) for k in ("set_code", "rarity", "field", "proposed")))

    # printings -----------------------------------------------------------

    def _listed_by_yugipedia(self) -> Dict[int, List[Tuple[str, str, str]]]:
        found: Dict[int, List[Tuple[str, str, str]]] = defaultdict(list)
        self.on_lists: Dict[str, Set[str]] = defaultdict(set)  # set prefix -> sources that list something of it
        for code, item in self.i.codes.items():
            self.on_lists[prefix_of(code)].update(source for seen in item["rarities"].values() for source in seen["sources"])
            # A regional code is only completed where this catalog has it; it never brings new ones in.
            if item["card_id"] is not None and (item["region"] in ENGLISH_REGIONS or code in self.codes):
                found[item["card_id"]] += [(code, rarity, seen["sets"][0]) for rarity, seen in item["rarities"].items()
                                           if "yugipedia" in seen["sources"]]
        return found

    def _candidates(self, card_id: int, new: Optional[RawCard]) -> Dict[Tuple[str, str], Dict[str, Any]]:
        """Every printing of a card that a source lists, by code and canonical rarity."""
        found: Dict[Tuple[str, str], Dict[str, Any]] = {}
        for s in (new or {}).get("card_sets") or []:
            code, rarity = (s.get("set_code") or "").strip(), normalize_rarity(s.get("set_rarity"))
            if code and rarity is None:
                self.unknown.append((new, s))
            elif code:
                found.setdefault((code.upper(), rarity.lower()), {**s, "set_code": code, "set_rarity": rarity})
        for code, rarity, set_name in self.by_yugipedia.get(self.same.get(card_id, card_id)) or ():
            found.setdefault((code, rarity.lower()), {"set_name": set_name, "set_code": code, "set_rarity": rarity})
        return found

    def _verdict(self, printing: Mapping[str, Any], have: Mapping[str, Set[str]]) -> Tuple[str, str]:
        """("add" | "review" | "announced", reason) for a printing the catalog does not have."""
        code, rarity = printing["set_code"].upper(), printing["set_rarity"]
        seen = self.i.codes.get(code) or {}
        found = (seen.get("rarities") or {}).get(rarity) or {}
        released = seen.get("released") or self.i.set_date(printing["set_code"], printing["set_name"])
        if released and released > self.i.today:
            return "announced", f"released {released}"
        if seen.get("problems"):
            return "review", seen["problems"][0]
        if found.get("status") == CONFLICT:
            other = sorted(r for r, f in seen["rarities"].items() if set(f["sources"]) != set(found["sources"]))
            source = "Yugipedia" if "yugipedia" in found["sources"] else "YGOPRODeck"
            return "review", f"only {source} lists this rarity; the other source lists {', '.join(other) or 'none'}"
        if not released:
            return "review", "release date unknown"
        listed = {r.lower() for r in seen.get("rarities") or {}}
        # Only a real rarity contradicts: old downloads also hold "New" or "2" here, which says nothing.
        extra = sorted(r for r in have.get(code, set()) - listed if normalize_rarity(r))
        if extra:
            return "review", f"the catalog has this code as {', '.join(extra)}, which no source lists"
        regional = REGIONAL_CODE.fullmatch(code)
        if regional and "ygoprodeck" not in (found.get("sources") or ()):
            english = (self.i.codes.get(f"{regional[1]}-EN{regional[2]}") or {}).get("rarities") or {}
            if rarity not in english and not self.i.complete(prefix_of(code), seen["region"]):
                return "review", "only the list for this region has this rarity, and that list is not complete"
        return "add", ""

    def _image(self, card: RawCard) -> Optional[int]:
        images = card.get("card_images") or []
        return images[0]["id"] if images else None

    def _new_printings(self, card: RawCard, candidates: Mapping[Tuple[str, str], Dict[str, Any]],
                       new_card: bool = False) -> List[Dict[str, Any]]:
        card_id = card["id"]
        have: Dict[str, Set[str]] = defaultdict(set)
        there = [*(card.get("card_sets") or []), *((self.view.get(card_id) or {}).get("card_sets") or [])]
        taken = {s["variant_id"] for s in there if s.get("variant_id")}
        for s in there:
            have[(s.get("set_code") or "").upper()].add((normalize_rarity(s.get("set_rarity")) or s.get("set_rarity") or "").lower())
        added = []
        for (code, rarity_key), printing in sorted(candidates.items()):
            if rarity_key in have.get(code, ()) or (
                    rarity_key in SAME_CARD_STOCK and have.get(code, set()) & SAME_CARD_STOCK):
                continue
            verdict, reason = self._verdict(printing, have)
            facts = {"set_code": printing["set_code"], "set_name": printing["set_name"], "rarity": printing["set_rarity"]}
            if verdict == "announced":
                self.result.announced.append({"language": self.i.language, "card_id": card_id, "name": card["name"],
                                              "reason": reason, "released": reason.split()[-1], **facts})
                continue
            image = printing.get("card_image_id") or self._image(card)
            variant_id = generate_variant_id(card_id, printing["set_code"], printing["set_rarity"], image, printing["set_name"])
            if verdict == "add" and variant_id in taken:
                verdict, reason = "review", "its id is taken by another printing"
            if verdict == "review":
                if new_card:  # once the card is there, the next run asks about them
                    self.result.left_out.append({"why": "not_confirmed", "card_id": card_id, "name": card["name"], "reason": reason, **facts})
                else:
                    self.review("printing", card_id, card["name"], reason, image_id=image, **facts)
                continue
            taken.add(variant_id)
            sources = ((self.i.codes.get(code) or {}).get("rarities") or {}).get(printing["set_rarity"], {}).get("sources") or ()
            mark = {"one_source": next(iter(sources))} if len(sources) == 1 else {}
            added.append({**printing, "variant_id": variant_id, "card_image_id": image, **mark})
        return added

    def _one_source(self, card: RawCard) -> RawCard:
        """Printings that came from one source: the mark goes when the other one lists them too. If that one contradicts,
        or the first does not list them any more, it is a question."""
        sets, changed = [], False
        for s in card.get("card_sets") or []:
            source, code = s.get("one_source"), (s.get("set_code") or "").upper()
            if source:
                item = self.i.codes.get(code) or {}
                listed = item.get("rarities") or {}
                found = listed.get(s["set_rarity"]) or {}
                others = sorted(r for r, f in listed.items() if set(f["sources"]) - {source})
                name = SOURCE_NAMES.get(source, source)
                reason = ""
                if len(found.get("sources") or ()) > 1:
                    s, changed = {k: v for k, v in s.items() if k != "one_source"}, True
                elif found and others:
                    reason = f"only {name} lists this rarity; the other source lists {', '.join(others)}"
                elif not found and source in self.on_lists.get(prefix_of(code), ()):  # else the list itself is missing
                    reason = f"{name} does not list it any more"
                if reason:
                    self.review("unlisted", card["id"], card["name"], reason, set_code=s["set_code"], set_name=s["set_name"],
                                rarity=s["set_rarity"], variant_id=s["variant_id"])
            sets.append(s)
        return {**card, "card_sets": sets} if changed else card

    def _renumbered(self) -> Dict[int, int]:
        """New numbers of cards the catalog has under a number the source does not know any more, by name and set code.
        The source names no old numbers, so it is a question; meanwhile, and if the answer is yes, there is no second
        card, and the new number's data goes to the card that is there."""
        gone: Dict[str, List[RawCard]] = defaultdict(list)
        for cards in (self.i.base, self.view):
            for card in cards:
                if card["id"] not in self.i.ygo and card["id"] not in {c["id"] for c in gone.get(name_key(card.get("name")), ())}:
                    gone[name_key(card.get("name"))].append(card)
        self.held: Set[int] = set()
        same: Dict[int, int] = {}

        def codes(card: Mapping[str, Any]) -> Set[str]:
            return {(s.get("set_code") or "").upper() for s in card.get("card_sets") or []} - {""}

        for number in self.i.ygo.at if gone else ():
            if number in self.i.base or number in self.view:
                continue
            new = self.i.ygo.get(number)
            for old in gone.get(name_key(new["name"]), ()):
                shared = sorted(codes(new) & codes(old))
                if not shared:
                    continue
                facts = {"field": "id", "proposed": number}
                answer = (self.i.decided.get(self._id("renumbered", old["id"], facts, "")) or {}).get("decision")
                if answer == "dismissed":
                    continue  # two cards
                self.held.add(number)
                if answer:
                    same[old["id"]] = number
                else:
                    self.review("renumbered", old["id"], old["name"], f"YGOPRODeck now has this card as {number}, with the same name and set code ({shared[0]})", current=old["id"], **facts)
        return same

    # fields --------------------------------------------------------------

    def _fields(self, card: RawCard, new: RawCard) -> Dict[str, Any]:
        card_id, language = card["id"], self.i.language
        old = self.i.previous.get(self.same.get(card_id, card_id))
        yp = self.i.yugipedia_cards.get(card_id)
        local = (self.overlay_cards.get(str(card_id)) or {}).get("fields") or {}
        for key in CARD_FIELDS:
            if key in local and new.get(key) not in (None, "", []) and not _eq(key, local[key], new[key]):
                self.result.left_out.append({"why": "own_change", "card_id": card_id, "name": card["name"], "language": language,
                                             "field": key, "current": local[key], "proposed": new[key]})
        changed = {}
        for key in CARD_FIELDS:
            current, proposed = card.get(key), new.get(key)
            if current == proposed or (current in (None, "") and proposed in (None, "")):
                continue
            open_ = self.i.waiting.get((card_id, key), _NOTHING) == proposed
            if not open_ and (old is None or old.get(key) == proposed):
                continue  # an old difference, not news: the reviewed update lists those
            facts = {"field": key, "current": current, "proposed": proposed}
            if key in local:
                continue
            if not open_ and old.get(key) != current:
                self.review("field", card_id, card["name"], "the catalog holds neither the old nor the new value", **facts)
                continue
            if proposed in (None, "", []):
                self.review("field", card_id, card["name"], "the source no longer has a value", **facts)
                continue
            if key == "desc":
                changed[key] = proposed
            elif key == "name":
                confirmed = ((yp or {}).get("names") or {}).get(language)
                if confirmed and confirmed.strip() == proposed.strip():
                    changed[key] = proposed
                else:
                    self.review("field", card_id, card["name"], UNCONFIRMED, **facts)
            elif key in STAT_FIELDS:
                if yp and _eq(key, _proposed(key, current, proposed, yp)[0], proposed) and _eq(key, yp.get(key), proposed):
                    changed[key] = proposed
                else:
                    self.review("field", card_id, card["name"], UNCONFIRMED, **facts)
            else:
                self.review("field", card_id, card["name"], "only YGOPRODeck says so", **facts)
        return changed

    # run -----------------------------------------------------------------

    def run(self) -> Plan:
        i, result = self.i, self.result
        self.unknown: List[Tuple[RawCard, RawCard]] = []
        self.same = self._renumbered()
        self.by_yugipedia = self._listed_by_yugipedia()
        for n, card in enumerate(i.base):
            if n % 500 == 0:
                i.check()
            new = i.ygo.get(self.same.get(card["id"], card["id"]))
            result.base.append(self._update(card, new, self._candidates(card["id"], new)))
        for card_id in i.ygo.at:
            if card_id in i.base or card_id in self.view or card_id in self.held:
                continue
            if (self.overlay_cards.get(str(card_id)) or {}).get("deleted"):
                continue
            new = i.ygo.get(card_id)
            added = self._new_printings({**new, "card_sets": []}, self._candidates(card_id, new), new_card=True)
            if added and self.change("card", card_id, name=new["name"], printings=len(added)):
                result.base.append({**new, "card_sets": added})
        self._unlisted_rows()
        for card, s in self.unknown:
            codes = {v.get("set_code") for v in (self.view.get(card["id"]) or {}).get("card_sets") or []}
            # "2" or "New artwork" next to a real rarity of the same code is a slip of the source, nothing to ask about.
            named = (self.i.codes.get((s.get("set_code") or "").strip().upper()) or {}).get("rarities")
            if card["id"] in self.view and s.get("set_code") not in codes and not named:
                result.left_out.append({"why": "no_rarity", "card_id": card["id"], "name": card["name"], "set_code": s.get("set_code"),
                                        "set_name": s.get("set_name"), "rarity": s.get("set_rarity")})
        return result

    def _update(self, card: RawCard, new: Optional[RawCard], candidates: Mapping[Tuple[str, str], Dict[str, Any]]) -> RawCard:
        card_id = card["id"]
        if card_id in self.doubled:
            return card  # a passcode listed twice is merged by the owner first (#641)
        updated = card
        if new is not None:
            fields = self._fields(card, new)
            fields = {key: value for key, value in fields.items()
                      if self.change("field", card_id, name=card["name"], field=key, current=card.get(key), proposed=value)}
            updated = self._refresh(card, new, fields)
        updated = self._one_source(updated)
        added = self._new_printings(updated, candidates)
        added = [s for s in added if self.change(
            "printing", card_id, name=card["name"], variant_id=s["variant_id"], set_code=s["set_code"],
            rarity=s["set_rarity"], set_name=s["set_name"])]
        if added:
            updated = {**updated, "card_sets": list(updated.get("card_sets") or []) + added}
        self._artworks(updated)
        self._doubts(updated)
        return updated

    def _doubts(self, card: RawCard) -> None:
        """Codes without any real rarity, and regional codes with fewer rarities than the English one, unless
        Yugipedia's list for the region shows that this is right."""
        have: Dict[str, Set[str]] = defaultdict(set)
        for s in [*(card.get("card_sets") or []), *((self.view.get(card["id"]) or {}).get("card_sets") or [])]:
            have[(s.get("set_code") or "").upper()].add(s.get("set_rarity") or "")
        real = {code: {normalize_rarity(r) or r for r in found if not rarities.is_junk(r)} for code, found in have.items()}
        for code, found in real.items():
            facts = {"card_id": card["id"], "name": card["name"], "rarities": sorted(found)}
            regional = REGIONAL_CODE.fullmatch(code)
            english = f"{regional[1]}-EN{regional[2]}" if regional else ""
            seen = (self.i.codes.get(code) or {}).get("rarities") or {}
            listed = {r for r, f in seen.items() if "yugipedia" in f["sources"]}
            missing = (listed or real.get(english, set())) - found
            if code and not found:
                self.result.doubts[code] = {"kind": "no_rarity", "missing": sorted(missing), "compared_with": None, **facts}
            elif regional and missing:
                self.result.doubts[code] = {"kind": "incomplete", "missing": sorted(missing),
                                            "compared_with": "Yugipedia" if listed else english, **facts}

    def _artworks(self, card: RawCard) -> None:
        """Codes that were printed with more artworks than the catalog has for them."""
        images = [image["id"] for image in card.get("card_images") or []]
        if len(images) < 2:
            return
        by_code: Dict[str, List[Mapping[str, Any]]] = defaultdict(list)
        for s in [*(card.get("card_sets") or []), *((self.view.get(card["id"]) or {}).get("card_sets") or [])]:
            by_code[(s.get("set_code") or "").upper()].append(s)
        for code, printings in sorted(by_code.items()):
            item = self.i.codes.get(code) or {}
            if item.get("region") not in ENGLISH_REGIONS or item.get("card_id") != card["id"] or (item.get("artworks") or 0) < 2:
                continue
            have = {s.get("card_image_id") or images[0] for s in printings}
            if len(have) < item["artworks"] and set(images) - have:
                self.review("artwork", card["id"], card["name"], f"this code has {item['artworks']} artworks", set_code=code,
                            set_name=printings[0].get("set_name"), artworks=item["artworks"],
                            current_images=[i for i in images if i in have], image_ids=[i for i in images if i not in have],
                            rarities=sorted({normalize_rarity(s.get("set_rarity")) for s in printings} - {None}))

    def _refresh(self, card: RawCard, new: RawCard, fields: Mapping[str, Any]) -> RawCard:
        """Fields as decided; prices always; pictures only added."""
        updated = {**card, **fields}
        priced = False
        if new.get("card_prices") and new["card_prices"] != card.get("card_prices"):
            updated["card_prices"], priced = new["card_prices"], True
        have = {image["id"] for image in card.get("card_images") or []}
        more = [image for image in new.get("card_images") or [] if image["id"] not in have and self.change(
            "artwork", card["id"], name=card["name"], field="card_images", current=None, proposed=image["id"])]
        if more:
            updated["card_images"] = list(card.get("card_images") or []) + more
        def named(s: Mapping[str, Any]) -> Tuple[Any, ...]:
            return s.get("set_code"), normalize_rarity(s.get("set_rarity")) or s.get("set_rarity"), s.get("set_name")

        prices = {named(s): s.get("set_price")
                  for s in new.get("card_sets") or []}
        sets = []
        for s in card.get("card_sets") or []:
            price = prices.get(named(s))
            if price is not None and price != s.get("set_price"):
                s, priced = {**s, "set_price": price}, True
            sets.append(s)
        if sets:
            updated["card_sets"] = sets
        self.result.prices += priced
        return updated

    def _unlisted_rows(self) -> None:
        """Yugipedia rows of sets that are not out yet, or without a rarity: announced, never a printing."""
        done = {(a["set_code"], a["rarity"]) for a in self.result.announced}
        for row in self.i.coming:
            card_id = (self.i.codes.get(row.code or "") or {}).get("card_id")
            for rarity in row.rarities or [None]:
                if (row.code, rarity) in done:
                    continue
                done.add((row.code, rarity))
                self.result.announced.append({
                    "language": self.i.language, "card_id": card_id, "name": row.card, "set_code": row.code,
                    "set_name": row.set, "rarity": rarity, "released": row.released,
                    "reason": f"released {row.released}" if row.released else "release date unknown"})


def plan(inputs: Inputs) -> Plan:
    return _Planner(inputs).run()
