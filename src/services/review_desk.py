"""Questions about scanned cards: what is unclear, what it could be, and the answer.

The questions are the ``needs_review`` cards of the scan session, so a card, its question and its answer cannot
drift apart. An answered card is ``ready`` in the session; nothing is written to a collection here.

Rules that must hold whatever a page sends:

* What the scanner did not read for certain has to be said by a person: ``<part>_needed`` names what is missing.
* The answer must be a printing the catalog knows, or the person says that the catalog lacks it.
* What the scanner takes for likely is only an order (``likely``). One press is enough only for a complete ``proposal``, and it says all of it.
* One answer for several cards counts for all or none, and never against something read for certain.
* "Accept all that are safe" leaves out every card with an open rarity, artwork, printing, language or edition.
"""

from __future__ import annotations

import uuid
from collections import Counter
from dataclasses import dataclass, replace
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from src.core.utils import language_of_code, transform_set_code
from src.services.printing_moves import chosen_now
from src.services.review_catalog import recommended_edition, recommended_index, review_options
from src.services.review_queue import ReviewItem, ReviewQueueService, has_unresolved_rarity_or_printing
from src.services.scan_printings import Printing, Printings, code_of, is_in, printed_code
from src.services.scan_session import OF_ONE_SAVE, PARTS, LikelyPrinting, ScanItem, ScanSession, SessionError, edition_words, summary_of
from src.services.scanner.finish_evidence import concrete_rarity

MAX_CHOICES = 60
STATUSES = ("pending", "skipped", "resolved", "discarded")
_NEEDED = {
    "card": "Say which card this is.", "printing": "Say which set code is printed on the card.", "rarity": "Say which rarity this card has.",
    "artwork": "Say which artwork this card shows.", "language": "Say in which language the card is printed.",
    "edition": "Say whether it is a 1st Edition.",
}


@dataclass(frozen=True)
class Answer:
    """What a person said. ``None`` = nothing said about it."""

    choice_id: Optional[str] = None
    card_id: Optional[int] = None
    set_code: Optional[str] = None
    rarity: Optional[str] = None
    image_id: Optional[int] = None
    variant_id: Optional[str] = None
    language: Optional[str] = None
    first_edition: Optional[bool] = None
    condition: Optional[str] = None
    storage: Optional[str] = None
    storage_given: bool = False  # tells "no storage" from "nothing said"
    quantity: Optional[int] = None
    not_in_catalog: bool = False
    edition_for_all: bool = False  # the edition is the answer for the other cards of the session too


def status_of(item: ScanItem) -> Optional[str]:
    if item.state == "needs_review":
        return "pending"
    if not item.asked:
        return None
    return {"ready": "resolved", "saved": "resolved", "removed": "discarded"}.get(item.state)


def language_with(item: ScanItem, new_code: str) -> Tuple[Optional[str], bool]:
    """The language of a card of which none is known, from the region in its set code, and whether it is concluded. ``None``: ask."""
    region, other = language_of_code(new_code), code_of(new_code) != code_of(item.set_code)
    if region:  # somebody may have said another language for all cards, or the text looks like one
        return (region, True) if other or item.language in (None, region) or "language" in item.derived else (None, False)
    # As in fields_of: a set code without a region is an English one, unless the text says something else.
    old = language_of_code(item.set_code or "") if other else None
    return (None, False) if set(item.other_languages) - {old} else ("EN", True)


def _is_new(printing: Printing, said: bool) -> bool:
    """Is it added to the catalog when the card is saved? A typed code that the catalog has only with other letters (``region``) is not,
    unless a person ``said`` that it exists, or chose it from the list."""
    return printing.source == "said" or printing.source == "region" and said


class ReviewDesk:
    def __init__(self, session: ScanSession, cards: Callable[[], Dict[str, List[Any]]],
                 old_queue: Callable[[], Optional[ReviewQueueService]] = lambda: None) -> None:
        self.session, self._cards, self._old_queue = session, cards, old_queue
        self.printings = Printings(cards)

    # ------------------------------------------------------------------ looking
    def items(self, status: Optional[str] = "pending") -> List[ScanItem]:
        """Oldest first."""
        return [item for item in self.session.state.items.values() if status_of(item) and status in (None, status_of(item))]

    def list(self, *, status: Optional[str] = "pending", question: Optional[str] = None, source: Optional[str] = None,
             q: str = "") -> Tuple[List[ScanItem], Dict[str, Dict[str, int]]]:
        """The cards, and the number of physical cards per question and source, each without its own filter."""
        words = q.casefold().split()
        found = [item for item in self.items(status) if all(word in self._text(item) for word in words)]
        by_question: Counter[str] = Counter()
        by_source: Counter[str] = Counter()
        for item in found:
            where = "import" if item.from_import else "scan"
            if source in (None, where):
                by_question[item.question or "card"] += item.quantity
            if question in (None, item.question or "card"):
                by_source[where] += item.quantity
        chosen = [item for item in found if question in (None, item.question or "card")
                  and source in (None, "import" if item.from_import else "scan")]
        return chosen, {"question": dict(by_question), "source": dict(by_source)}

    @staticmethod
    def _text(item: ScanItem) -> str:
        return " ".join(filter(None, (item.name, item.set_code, item.read_code, item.question, item.note, *item.codes, *item.rarities))).casefold()

    def question(self, item_id: str, seen: Optional[int] = None) -> ScanItem:
        item = self.session.as_seen(self.session.item(item_id), seen)
        if status_of(item) is None:
            raise SessionError("no_question", "There is no question about this card.", status=404)
        return item

    def _old_entry(self, item: ScanItem) -> Optional[ReviewItem]:
        queue = self._old_queue() if item.review_entry else None
        return queue.get_item(item.review_entry) if queue and item.review_entry else None

    def choices(self, item: ScanItem) -> Tuple[List[Printing], Optional[Printing]]:
        """The printings to choose from, and the one to offer first: never one whose rarity would be a guess."""
        entry = self._old_entry(item)
        if entry is not None:
            found, best = self._old_choices(entry)
            return found, best if self.safe(entry) else None
        if item.card_id is None:
            return [], None
        codes = list(dict.fromkeys(code_of(code) for code in (item.set_code, item.read_code, *item.codes) if code))
        found = self.printings.choices(item.card_id, codes, item.rarities, item.image_id)
        first = self._likely(item)
        proposed = self._proposed(item)
        found = list({p.id: p for p in [*([proposed] if proposed else []), *first, *found]}.values())
        if proposed:
            return found[:MAX_CHOICES], proposed
        # Offered first only if everything the scanner is sure of leaves exactly this one.
        fits = [p for p in found if ("printing" not in item.certain or p.set_code == code_of(item.set_code))
                and p.rarity == item.rarity]
        return found[:MAX_CHOICES], fits[0] if len(fits) == 1 and "rarity" in item.certain else None

    def _as(self, item: ScanItem, one: LikelyPrinting) -> List[Printing]:
        """A printing the scanner names, in the words of the catalog."""
        found = [p for p in self.printings.with_code(item.card_id, one.set_code)
                 if p.rarity.casefold() == one.rarity.casefold() and (one.image_id is None or p.image_id in (None, one.image_id))]
        return sorted(found, key=lambda p: (p.source != "catalog", p.variant_id != one.variant_id, p.image_id != one.image_id))

    def _proposed(self, item: ScanItem) -> Optional[Printing]:
        found = self._as(item, item.proposal) if item.proposal and item.state == "needs_review" else []
        return found[0] if found and found[0].source == "catalog" and (found[0].image_id is not None or item.image_id is not None) else None

    def likely(self, item: ScanItem) -> List[str]:
        """The choices to show first. None if the scanner read no set code: then its order says next to nothing."""
        if not any(one.read for one in item.likely) or self._old_entry(item) is not None:
            return []
        return [p.id for p in self._likely(item)]

    def _likely(self, item: ScanItem) -> List[Printing]:
        """Every rarity of the set code that is proposed and of those that were read, the likely ones first; then what the scanner names of other codes."""
        proposed = self._proposed(item)
        named = [*([proposed] if proposed else []), *(p for one in item.likely for p in self._as(item, one)[:1])]
        read = list(dict.fromkeys([*([proposed.set_code] if proposed else []), *(code_of(one.set_code) for one in item.likely if one.read)]))
        found: List[Printing] = []
        for code in read:
            of_code = [p for p in named if p.set_code == code]
            more = [p for p in self.printings.with_code(item.card_id, code) if concrete_rarity(p.rarity)
                    and p.rarity.casefold() not in {one.rarity.casefold() for one in of_code}]
            fits = {p.rarity.casefold() for p in more if p.image_id in (None, item.image_id)}  # then not its other artworks
            found += [*of_code, *(p for p in more if p.image_id in (None, item.image_id) or p.rarity.casefold() not in fits)]
        return list({p.id: p for p in [*found, *named]}.values())

    def _old_choices(self, entry: ReviewItem) -> Tuple[List[Printing], Optional[Printing]]:
        rows = [row for row in review_options(entry, self._cards()) if concrete_rarity(row["rarity"])]
        if rows:
            best = recommended_index(entry, rows)
            found = [self._sourced(Printing(row["card_id"], row["name"], code_of(row["set_code"]), row["rarity"], row["image_id"], row["variant_id"],
                                            row.get("set_name") or "", row.get("provenance") or "saved")) for row in rows]
            return found[:MAX_CHOICES], found[best] if best is not None and best < MAX_CHOICES else None
        found = [Printing(c.card_id, c.name, code_of(c.set_code), c.rarity, c.image_id, c.variant_id, "", "saved")
                 for c in entry.candidates if c.card_id and c.set_code and concrete_rarity(c.rarity)]
        return found, found[0] if self.safe(entry) else None

    def _sourced(self, printing: Printing) -> Printing:
        """The older scanner calls a rarity of a German card that it only knows from the English printing a ``reference``. That is a
        ``region``, unless the catalog has the German printing by now."""
        if printing.source != "reference":
            return printing
        listed = any(p.set_code == printing.set_code and p.rarity.casefold() == printing.rarity.casefold() and (printing.image_id is None or p.image_id in (None, printing.image_id))
                     for p in self.printings.of(printing.card_id))
        return replace(printing, source="saved" if listed else "region")

    def offered(self, item: ScanItem, best: Optional[Printing]) -> Dict[str, Any]:
        """Language and edition to show first. ``complete``: the scanner has an answer for everything, so one press on
        ``best`` says it all. Otherwise an open edition is asked; only what was said for all cards stands there to be
        checked, if the picture says nothing at all. What only looks like a 1st Edition is never chosen beforehand."""
        if best and item.proposal and best == self._proposed(item):
            return {"language": item.proposal.language, "first_edition": item.proposal.first_edition, "complete": True}
        entry = self._old_entry(item)
        first = item.first_edition if "edition" in item.certain or item.from_import or entry is not None else None
        if item.first_edition is None and not (item.looks_first or item.looks_other or item.from_import):
            first = self.session.state.settings.same_for_all.first_edition
        if entry is not None and entry.raw_metadata.get("hybrid"):
            # It was read on the card itself, so it holds whichever printing is chosen.
            edition = recommended_edition(entry, {"card_id": entry.card_id, "set_code": entry.set_code})
            if edition or item.first_edition is not None:
                first = None if edition is None else edition == "1st Edition"
        return {"language": language_of_code((best.set_code if best else item.set_code) or "") or item.language, "first_edition": first, "complete": False}

    def confidence(self, item: ScanItem) -> Optional[float]:
        """Of the older queue only; the scanner of today says what is certain, not how much."""
        entry = self._old_entry(item)
        if entry is None or not entry.candidates:
            return None
        top = entry.candidates[0].confidence
        return min(top, entry.overall_confidence) if entry.overall_confidence > 0 else top

    @staticmethod
    def safe(entry: Optional[ReviewItem]) -> bool:
        """May be accepted together with others: nothing about it is open."""
        if entry is None or has_unresolved_rarity_or_printing(entry):
            return False
        read = entry.field_confidences
        top = entry.candidates[0]
        return bool(top.card_id and top.set_code) and (entry.source == "import" or bool(read.get("language") and read.get("edition")))

    def can_accept(self, item: ScanItem) -> bool:
        entry = self._old_entry(item)
        if item.state != "needs_review" or entry is None or not self.safe(entry):
            return False
        top = entry.candidates[0]
        return self.session.core.contradiction(top.card_id, top.set_code, top.language) is None

    # ------------------------------------------------------------------ the language of the card
    def _kept(self, item: ScanItem, card_id: Optional[int], named: str, said: Optional[str], *, read: bool = False, bare: bool = False) -> Tuple[str, Optional[str]]:
        """The set code and the language of a card for which a person named a printing by the code ``named``: chosen or typed, on
        a page or over the API. A code only chooses the printing, never the language: the one of the card stays, unless another
        one is ``said``, and the code is written in it. ``None``: nothing is known about the language, then the code says it.
        ``read``: the code was read on the card itself, so it is no choice against a language that is only supposed.
        ``bare``: no letters were named, those in ``named`` are of the catalog and say nothing."""
        language = said or (item.language if "language" in item.certain else None)
        listed = any(p.set_code == named for p in self.printings.of(card_id))
        if language is None and bare:
            raise self._needed(item, "language", first=item.language or language_of_code(item.set_code or ""))
        if language is None:
            # The letters of the code that was read count too, if a printing of the catalog is named: those are mostly English.
            supposed = () if read else (item.language, language_of_code(item.set_code or "") if listed else None)
            other = next((one for one in supposed if one and not is_in(named, one)), None)
            if other:  # perhaps a German card: it does not become an English one without a word
                raise self._needed(item, "language", first=other)
            return named, None
        if is_in(named, language):
            return named, language
        code = transform_set_code(named, language)
        if code == named and listed and said is None:  # no letters to change
            raise self._needed(item, "language", first="EN", why=f"The catalog has {named} in English only. Say in which language the card is printed, or choose another printing.")
        return code, language

    def _in_code(self, printing: Printing, code: str) -> Printing:
        """The same printing with the letters of another language. It is not new to the catalog, only listed there in English."""
        if code == printing.set_code:
            return printing
        listed = next((p for p in self.printings.of(printing.card_id) if p.set_code == code and p.rarity.casefold() == printing.rarity.casefold()
                       and p.image_id in (None, printing.image_id)), None)
        return listed or replace(printing, set_code=code, variant_id=None)

    # ------------------------------------------------------------------ answering
    def resolve(self, item_ids: Sequence[str], answer: Answer, *, seen: Optional[Mapping[str, int]] = None) -> List[ScanItem]:
        """Answer one question, or several with the same answer: all or none. ``seen``: the revision the person looked at, by
        card; a card that a person changed since is not answered. What was read since does not count against the answer."""
        with self.session.lock:
            items = self._pending(item_ids, seen, answering=True)
            planned = [(item, self._complete(item, answer, several=len(items) > 1)) for item in items]
            return self._store(planned, answer.quantity, answer.first_edition if answer.edition_for_all else None)

    def accept_safe(self, item_ids: Optional[Sequence[str]], min_confidence: float, seen: Optional[Mapping[str, int]] = None) -> List[ScanItem]:
        with self.session.lock:
            items = self.session.open_items([item.id for item in self._pending(item_ids)], seen) if item_ids else self.items("pending")
            planned = []
            for item in items:
                if self.can_accept(item) and (self.confidence(item) or 0.0) >= min_confidence:
                    entry = self._old_entry(item)
                    assert entry is not None
                    top = entry.candidates[0]
                    planned.append((item, self._complete(item, Answer(
                        card_id=top.card_id, set_code=top.set_code, rarity=top.rarity, image_id=top.image_id, variant_id=top.variant_id,
                        language=top.language, first_edition=top.first_edition), several=False)))
            return self._store(planned, None) if planned else []

    def _pending(self, item_ids: Sequence[str], seen: Optional[Mapping[str, int]] = None, answering: bool = False) -> List[ScanItem]:
        """One card is answered as the person saw it, whatever was read since. Of a group nobody looked at each card."""
        late = len(item_ids) == 1
        for item_id in item_ids:
            item = self.question(item_id, (seen or {}).get(item_id) if late else None)
            if item.state not in ("needs_review", "reading"):
                raise SessionError("already_answered", "This question was already answered.",
                                   current={"id": item.id, "revision": item.revision, "state": item.state})
            if item.question == "product" and answering:
                raise SessionError("product_needed", "Say from which opened product this card is, or that it is from none.", status=422, field="opening_id",
                                   current={"item_id": item.id})
        items = self.session.open_items(item_ids, seen, late=late)
        return [self.session.as_seen(item, (seen or {}).get(item.id)) for item in items] if late else items

    def _store(self, planned: List[Tuple[ScanItem, Dict[str, Any]]], quantity: Optional[int], for_all: Optional[bool] = None) -> List[ScanItem]:
        """``for_all``: the edition that also counts for the other cards. One press is one step, so one undo takes back both."""
        items, done = [item for item, _ in planned], []
        own = {item.id for item in items}
        others = {} if for_all is None else {i: fields for i, fields in self.session.edition_said(for_all).items() if i not in own}
        summary = summary_of("Answered", [item.model_copy(update=fields) for item, fields in planned])
        if for_all is not None and others:
            summary += f", {edition_words(for_all, len(others))} more".replace("cards more", "more cards").replace("card more", "more card")
        with self.session.change(summary, undo="review") as draft:
            if for_all is not None:
                self.session.say_edition(draft, for_all, others)
            for item, fields in planned:
                fields = {**fields, "state": "ready", "certain": PARTS, "question": item.question, "edited": True, "for_all": (),
                          **({"is_copy": True} if item.question == "possible_copy" else {})}
                answered = draft.change(item, **fields, quantity=1)
                done.append(answered)
                extra = answered.model_dump(exclude={"id", "order", "revision", "created_at", "changed_at", "position", *OF_ONE_SAVE})
                for _ in range((quantity or item.quantity) - 1):  # each physical card is an item of its own
                    done.append(draft.add(uuid.uuid4().hex, **{**extra, "source": "copy", "copy_of": item.id, "position": draft.next_position()}))
        self.session.done_with([*own, *(i for i, fields in others.items() if fields.get("state") == "ready")])
        return [self.session.item(item.id) for item in done]  # one of them may be asked about once more

    def _complete(self, item: ScanItem, answer: Answer, *, several: bool) -> Dict[str, Any]:
        """Every part of the card from the answer or from a certain reading, or an error that says what is missing."""
        chosen = self._chosen(item, answer)
        if chosen and answer.image_id is not None and chosen.image_id not in (None, answer.image_id):
            raise SessionError("answers_differ", "This printing has another artwork.", status=422, field="image_id", current={"item_id": item.id})
        card_id = chosen.card_id if chosen else answer.card_id or item.card_id
        named = chosen.set_code if chosen else self.printings.understood(card_id, answer.set_code)
        named = printed_code(named) or named  # what is no set code is refused in _find
        if not named and "printing" in item.certain and card_id == item.card_id:  # read without letters: nobody names it, and it means another one
            read_code = code_of(item.set_code)
            named = read_code if self.printings.lettered(card_id, read_code) != read_code else named
        bare, named = named, named if answer.not_in_catalog else self.printings.lettered(card_id, named)
        written, kept = self._kept(item, card_id, named, answer.language, read=chosen is not None and chosen.source != "catalog", bare=bare != named) if named else (None, None)
        said: Dict[str, Any] = {
            "card": chosen.card_id if chosen else answer.card_id,
            "printing": written,
            "rarity": chosen.rarity if chosen else (answer.rarity or "").strip() or None,
            "artwork": chosen.image_id if chosen and chosen.image_id is not None else answer.image_id,
            "language": answer.language or kept, "edition": answer.first_edition,
        }
        read = {"card": item.card_id, "printing": item.set_code, "rarity": item.rarity, "artwork": item.image_id,
                "language": item.language, "edition": item.first_edition}
        other_card = said["card"] is not None and said["card"] != item.card_id
        if several:
            against = [part for part in PARTS if part in item.certain and said[part] is not None and said[part] != read[part]]
            if against:
                raise SessionError("answers_differ", f"{item.name or 'One card'} was read differently ({', '.join(against)}). Answer it on its own.",
                                   status=422, field=against[0], current={"item_id": item.id})
        other_code = said["printing"] is not None and code_of(said["printing"]) != code_of(item.set_code)
        concluded = False
        code = said["printing"] or (item.set_code if "printing" in item.certain and not other_card else None)
        if said["language"] is None and code and (other_code or "language" not in item.certain):
            said["language"], concluded = language_with(item, code)
            if said["language"] is None:
                raise self._needed(item, "language", code)
        full: Dict[str, Any] = {}
        for part in ("card", "printing", "rarity", "language", "edition"):
            # What was read belongs to the card that was read; another card needs its own printing.
            usable = part in item.certain and not (other_card and part in ("printing", "rarity"))
            full[part] = said[part] if said[part] is not None else read[part] if usable else None
            if full[part] is None or (part == "rarity" and not concrete_rarity(full[part])):
                raise self._needed(item, part)
        artwork = said["artwork"] if said["artwork"] is not None else read["artwork"] if "artwork" in item.certain and not other_card else None
        printing = chosen or self._find(item, answer, {**full, "printing": named or full["printing"]}, artwork)
        if written:
            printing = self._in_code(printing, written)
        self._check_older_rules(item, full, printing, several)
        self.session.refuse_contradiction(item, full["card"], printing.set_code, full["language"])
        fields = dict(card_id=full["card"], name=printing.name, set_code=printing.set_code, rarity=printing.rarity,
                      image_id=printing.image_id if printing.image_id is not None else self._artwork(item, full["card"], artwork),
                      variant_id=printing.variant_id, language=full["language"], first_edition=full["edition"], new_printing=_is_new(printing, answer.not_in_catalog or chosen is not None),
                      derived=("language",) if concluded else () if answer.language is not None or other_code and not kept else item.derived)
        if any(said[part] is not None for part in ("card", "printing", "rarity", "artwork")):
            fields["corrected"] = chosen_now(item.corrected)
        if answer.condition:
            fields["condition"] = answer.condition
        if answer.storage_given:
            fields["storage"] = answer.storage
        return fields

    @staticmethod
    def _needed(item: ScanItem, part: str, code: Optional[str] = None, first: Optional[str] = None, why: Optional[str] = None) -> SessionError:
        """``first``: the language to offer first; otherwise it is the one of the region in ``code``, the set code that was chosen."""
        return SessionError(f"{part}_needed", why or _NEEDED[part], status=422, field=part,
                            current={"item_id": item.id, **({"code_language": first or language_of_code(code or "")} if part == "language" else {})})

    def _chosen(self, item: ScanItem, answer: Answer) -> Optional[Printing]:
        if answer.choice_id is None:
            return None
        # Of a group each card has its own choices; an id means the same printing for all of them.
        found = next((p for p in (*self.choices(item)[0], *self.printings.of(item.card_id)) if p.id == answer.choice_id), None)
        if found is None:
            raise SessionError("choices_changed", "The catalog changed, so this choice is gone. Look at the card again.", current={"item_id": item.id})
        return found

    def _artwork(self, item: ScanItem, card_id: int, said: Optional[int]) -> Optional[int]:
        """The artwork of a printing for which the catalog names none. Guessed only if there is just one."""
        arts = self.printings.artworks(card_id)
        if said is not None and arts and said not in arts:
            raise SessionError("artwork_unknown", "This card does not have that artwork.", status=422, field="artwork", current={"item_id": item.id})
        if said is None and len(arts) > 1:
            raise self._needed(item, "artwork")
        return said if said is not None else next(iter(arts), None)

    def _find(self, item: ScanItem, answer: Answer, full: Dict[str, Any], artwork: Optional[int]) -> Printing:
        name = self.printings.name(full["card"])
        if name is None:
            raise SessionError("card_unknown", "The catalog does not have this card.", status=422, field="card", current={"item_id": item.id})
        found = self.printings.find(full["card"], full["printing"], full["rarity"], artwork, answer.variant_id, exact=answer.not_in_catalog)
        if len(found) > 1:
            if len({p.image_id for p in found}) > 1:
                raise self._needed(item, "artwork")
            return found[0]
        if found:
            return found[0]
        if not answer.not_in_catalog:
            raise SessionError("printing_unknown", "The catalog does not have this printing. Choose another one, or say that it is missing there.",
                               status=422, field="printing", current={"item_id": item.id})
        code = printed_code(full["printing"])
        if code is None:  # it would stay in the collection and in the catalog like that, and never fit the real printing
            raise SessionError("set_code_unclear", "Enter the set code as it is printed, for example LOB-EN001.", status=422, field="set_code",
                               current={"item_id": item.id})
        meant = self.printings.meant(code)
        if meant:
            raise SessionError("set_code_unclear", f"Did you mean {meant}? Enter the set code with zeros, not with the letter O.", status=422, field="set_code",
                               current={"item_id": item.id, "meant": meant})
        return Printing(full["card"], name, code, full["rarity"], source="said")

    def _check_older_rules(self, item: ScanItem, full: Dict[str, Any], printing: Printing, several: bool) -> None:
        """Questions of the older scanner keep its rules (``review_queue``), which know its evidence."""
        entry, queue = self._old_entry(item), self._old_queue()
        if entry is None or queue is None or not entry.raw_metadata.get("hybrid"):
            return
        if several:
            raise SessionError("answer_alone", f"{item.name} has to be answered on its own.", status=422, current={"item_id": item.id})
        try:
            queue._build_resolution_for_item(entry, resolution_mode="manual_override", manual_override={
                "card_id": printing.card_id, "name": printing.name, "set_code": printing.set_code, "rarity": printing.rarity,
                "image_id": printing.image_id, "variant_id": printing.variant_id, "language": full["language"],
                "first_edition": full["edition"], "edition": "1st Edition" if full["edition"] else "Unlimited"})
        except ValueError as error:
            raise SessionError("printing_unknown", str(error), status=422, field="printing", current={"item_id": item.id}) from None

    def corrected(self, item_id: str, printing_id: str, card_id: Optional[int] = None, image_id: Optional[int] = None,
                  language: Optional[str] = None) -> Dict[str, Any]:
        """Another printing for a card without a question, as fields of the item. Its language stays, if no other one is said."""
        item = self.session.item(item_id)
        found = next((p for p in self.printings.choices(card_id or item.card_id) if p.id == printing_id), None)
        if found is None:
            raise SessionError("printing_unknown", "The catalog does not have this printing any more.", status=422, field="printing_id")
        code, kept = self._kept(item, found.card_id, found.set_code, language)
        return self._corrected(item, self._in_code(found, code), image_id, language or kept)

    def corrected_by_code(self, item_id: str, set_code: str, rarity: str, card_id: Optional[int] = None, image_id: Optional[int] = None,
                          language: Optional[str] = None, not_in_catalog: bool = False) -> Dict[str, Any]:
        """Any set code and rarity, also those the catalog lacks, if the person says that they exist. The language stays as in :meth:`corrected`."""
        item = self.session.item(item_id)
        card = card_id or item.card_id
        if card is None:
            raise self._needed(item, "card")
        rarity = rarity.strip()
        if not concrete_rarity(rarity):
            raise self._needed(item, "rarity")
        answer = Answer(not_in_catalog=not_in_catalog)
        typed = self.printings.understood(card, set_code)
        typed = printed_code(typed) or typed
        named = typed if not_in_catalog else self.printings.lettered(card, typed)
        found = self._find(item, answer, {"card": card, "printing": named, "rarity": rarity}, image_id)
        code, kept = self._kept(item, card, found.set_code, language, bare=named != typed)
        return self._corrected(item, self._in_code(found, code), image_id, language or kept, said_new=not_in_catalog)

    def _corrected(self, item: ScanItem, found: Printing, image_id: Optional[int], language: Optional[str], said_new: bool = True) -> Dict[str, Any]:
        spoken: Dict[str, Any] = {}
        if language is None and code_of(found.set_code) != code_of(item.set_code):
            now, concluded = language_with(item, found.set_code)
            if now is None:
                raise self._needed(item, "language", found.set_code)
            spoken = {"language": now, "derived": ("language",) if concluded else ()}
        artwork = found.image_id if found.image_id is not None else self._artwork(item, found.card_id, image_id)
        return dict(card_id=found.card_id, name=found.name, set_code=found.set_code, rarity=found.rarity, image_id=artwork,
                    variant_id=found.variant_id, new_printing=_is_new(found, said_new), **spoken)

    # ------------------------------------------------------------------ later, never, again
    def one_more(self, item_ids: Sequence[str], seen: Optional[Mapping[str, int]] = None) -> List[ScanItem]:
        with self.session.lock:
            return self.session.confirm_copies([item.id for item in self._pending(item_ids, seen)], seen)

    def skip(self, item_id: str) -> ScanItem:
        """Does nothing any more, for old scripts: the card stays open."""
        with self.session.lock:
            return self._pending([item_id])[0]

    def discard(self, item_ids: Sequence[str], seen: Optional[Mapping[str, int]] = None) -> int:
        with self.session.lock:
            return self.session.remove([item.id for item in self._pending(item_ids, seen)], scope="review")

    def reopen(self, item_id: str) -> ScanItem:
        """A discarded card is asked about again."""
        with self.session.lock:
            item = self.question(item_id)
            if status_of(item) != "discarded":
                raise SessionError("not_closed", "Only a discarded card can be opened again.")
            with self.session.change(summary_of("Opened again:", [item]), undo="review") as draft:
                return draft.change(item, state="needs_review", asked=True, edited=True)

    def groups(self) -> List[Dict[str, Any]]:
        """Cards with the same question, the largest group first."""
        buckets: Dict[Tuple[Any, ...], List[ScanItem]] = {}
        for item in self.items("pending"):
            buckets.setdefault((item.card_id or item.name, code_of(item.set_code), item.question), []).append(item)
        groups = []
        for (_, code, question), items in buckets.items():
            found = [{choice.rarity for choice in self.choices(item)[0]} for item in items]
            groups.append({
                "id": min(item.id for item in items), "question": question or "card", "card_id": items[0].card_id, "name": items[0].name,
                "set_code": code or None, "image_id": items[0].image_id, "items": [{"id": item.id, "revision": item.revision} for item in items],
                "quantity": sum(item.quantity for item in items), "rarities": sorted(set.intersection(*found)) if found else []})
        return sorted(groups, key=lambda group: (-group["quantity"], group["name"] or "", group["id"]))
