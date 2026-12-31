"""What the catalogue says about a card, prepared for recognition.

The catalogue supplies *candidates*, never evidence. Records with the same
English name are one card here: the catalogue sometimes lists a card twice
under two passcodes, with the printed code on only one of them.
"""
import math
import re
from array import array
from collections import defaultdict
from dataclasses import dataclass, field, replace
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

import numpy as np
from rapidfuzz import fuzz, process

from src.core.utils import normalize_card_name

from .facts import Facts, FactIndex, facts_of

REGIONS = ("EN", "DE", "FR", "IT", "SP", "PT")
LEGACY_REGIONS = {"E": "EN", "G": "DE", "F": "FR", "I": "IT", "S": "SP", "P": "PT"}
_REGIONAL = re.compile(r"([A-Z0-9]+)-(EN|DE|FR|IT|SP|PT)([A-Z]*\d+)")
_LEGACY = re.compile(r"([A-Z0-9]+)-([EGFISP]?)(\d+)")
_WORD = re.compile(r"[a-z]{4,}")
# Glyphs a reader confuses at this print size. Used to compare, never to report.
_FOLD = str.maketrans("OQDILSZBG", "000115286")


def fold(text: str) -> str:
    """One spelling for look-alike glyphs, without punctuation."""
    return re.sub(r"[^A-Z0-9]", "", text.upper()).translate(_FOLD)


# What a reader, made for ordinary print, calls the small glyphs of a set code instead: shares against the right glyph,
# counted on recorded cards and equal on those kept for checking.
DIGIT_SEEN_AS = {"0": {"O": .6, "U": .1}, "1": {"I": .3, "T": .1}, "4": {"A": .1}, "5": {"S": 1.},
                 "7": {"T": .15}, "8": {"S": .15}}
# Further pairs that are taken for each other in both directions, mostly in the region: "FN" and "1N" for "EN".
_ALSO_ALIKE = ("38", "EF", "E1", "FP")
_ALIKE = {frozenset(map(fold, pair)) for pair in (*_ALSO_ALIKE, *(a + b for a, seen in DIGIT_SEEN_AS.items() for b in seen))}
MISREAD, APART = 2, 2       # so many such glyphs in one code; and any other code of the card so many further away


def misread(read: str, code: str) -> Optional[int]:
    """How many glyphs of this code were taken for one that looks similar. ``None``: it is another code. Spelling and
    glyphs that ``fold`` makes equal count nothing."""
    one, other = fold(read), fold(code)
    wrong = [frozenset(pair) for pair in zip(one, other) if pair[0] != pair[1]]
    return len(wrong) if len(one) == len(other) and all(pair in _ALIKE for pair in wrong) else None


def nearest(read: str, codes: Iterable[str]) -> Optional[str]:
    """The one of these codes that was read, small misreadings aside. ``None`` if none is close, or two are."""
    close = sorted((count, code) for code in codes if (count := misread(read, code)) is not None)
    if not close or close[0][0] > MISREAD or len(close) > 1 and close[1][0] - close[0][0] < APART:
        return None
    return close[0][1]


def _rarity(text: Optional[str]) -> str:
    """The rarity, or "" where the catalogue has a note about the print run instead (``New``, ``Reprint``, ``2``)."""
    text = (text or "").strip()
    return "" if text.isdigit() or text.casefold() in ("new", "reprint") else text


_NO_FIRST = re.compile(r"duel terminal|\blimited (?:edition|pack)", re.IGNORECASE)


def words(text: str) -> List[str]:
    from src.core.utils import _CARD_NAME_TRANS_TABLE
    return _WORD.findall((text or "").translate(_CARD_NAME_TRANS_TABLE).lower())


@dataclass(frozen=True)
class Printing:
    card_id: int
    code: str
    rarity: str
    image_id: Optional[int]
    variant_id: Optional[str]
    no_first: bool = False          # a Duel Terminal or Limited printing: there is no first edition of it


@dataclass
class Card:
    """All catalogue records of one card name."""
    name: str
    ids: List[int] = field(default_factory=list)
    images: List[int] = field(default_factory=list)
    owners: Dict[int, int] = field(default_factory=dict)      # artwork -> catalogue record
    link: bool = False
    pendulum: bool = False
    printings: Dict[str, List[Printing]] = field(default_factory=dict)
    names: Set[str] = field(default_factory=set)              # folded, in every language
    text_starts: Set[str] = field(default_factory=set)        # the same for the first words of a spell or trap
    _spellings: Optional[Dict[str, str]] = None

    def spellings(self) -> Dict[str, str]:
        """Every code this card can carry -> the catalogue code it belongs to.

        The local catalogue is mostly English; a German card shows the same
        code with another region.
        """
        if self._spellings is None:
            found = {code: code for code in self.printings}
            for code in self.printings:
                match = _REGIONAL.fullmatch(code)
                if match:
                    for region in REGIONS:
                        found.setdefault(f"{match[1]}-{region}{match[3]}", code)
                    continue
                match = _LEGACY.fullmatch(code)
                if match:
                    for region in LEGACY_REGIONS:
                        if region != "E":
                            found.setdefault(f"{match[1]}-{region}{match[3]}", code)
            self._spellings = found
        return self._spellings

    def rarities(self, code: str) -> Tuple[Set[str], bool]:
        """The rarities a printed code can have, and whether the catalogue is clear about them.

        Regional listings are often incomplete. When the English code of the same number has
        rarities the regional one lacks, all of them are possible and none is certain.
        """
        listed = {p.rarity for p in self.printings.get(self.spellings().get(code, code), ())}
        match = _REGIONAL.fullmatch(code) or _LEGACY.fullmatch(code)
        english = {p.rarity for region in ("EN", "E", "") for p in self.printings.get(
            f"{match[1]}-{region}{match[3]}", ())} if match else set()
        found = (listed | english) - {""}
        return found, bool(listed) and "" not in listed and not (english - {""}) - listed


def code_language(code: str) -> Optional[str]:
    """The language a printed code states, or None when it carries no region."""
    match = _REGIONAL.fullmatch(code)
    if match:
        return match[2]
    match = _LEGACY.fullmatch(code)
    return LEGACY_REGIONS.get(match[2]) if match and match[2] else None


# Printed only on Spanish cards: the other languages say "Edition", "Edizione", "Edição", "Effect", "Effekt", "Effet",
# "Effetto", "Efeito", "Trap", "Falle", "Piège", "Trappola" and "Armadilha". "Carta Mágica" is in Portuguese texts too.
_SPANISH = re.compile(r"\b(edici[oó]n|efecto|trampa)\b", re.IGNORECASE)


def says_spanish(texts: Iterable[str]) -> bool:
    """Whether a printed word that only Spanish cards carry is among the lines."""
    return any(_SPANISH.search(text) for text in texts)


def spanish_form(code: str, spellings: Dict[str, str]) -> str:
    """The same printing as a Spanish card prints it, or ``code`` if the card has no such spelling."""
    regional, legacy = _REGIONAL.fullmatch(code), _LEGACY.fullmatch(code)
    if regional:
        form = f"{regional[1]}-SP{regional[3]}"
    elif legacy and legacy[2]:
        form = f"{legacy[1]}-S{legacy[3]}"
    else:
        return code
    return form if spellings.get(form) == spellings.get(code, code) else code


def _place_in_set(code: str) -> Optional[Tuple[str, str]]:
    """Set and number of a code, the same in every language."""
    match = _REGIONAL.fullmatch(code) or _LEGACY.fullmatch(code)
    return (match[1], match[3]) if match else None


@dataclass(frozen=True)
class NameMatch:
    card: Card
    title: float      # 0..1 similarity of a read line to the printed name
    text: float       # 0..1 overlap of the read effect text
    passcode: bool
    language: str
    heading: bool = False     # the title was read where a title stands, above everything else
    tied: bool = False        # another language, none of them English, fits just as well
    facts: float = 0.         # type line, values and pieces of codes: above 0 they fit, below they contradict

    @property
    def score(self) -> float:
        return self.title + self.text + (1.0 if self.passcode else 0.0)

    @property
    def language_read(self) -> bool:
        """Whether the effect text says which language it is."""
        return self.text >= .3 and not self.tied

    @property
    def named(self) -> bool:
        """Enough to show a name for review: a strong title in its place, or two areas that agree.

        A name further down may be quoted by another card's text, and the text
        alone is shared by whole families.
        """
        if self.heading and self.title >= .9:
            return True
        if self.passcode:
            return self.title >= .8 or self.text >= .3
        return self.title >= .85 and self.text >= .3 or self.title >= .97 and self.text >= .2

    @property
    def confirmed(self) -> bool:
        """As good as its artwork: the title and the whole passcode, which no other card has, or title, effect text and
        what the card says about itself. Then the title in full: cards of a series ("LV2", "LV4") differ in one
        character and share the rest. The passcode alone may be the one of a card that shows below."""
        return self.passcode and self.title >= .8 or self.title >= .97 and self.text >= .5 and self.facts >= 10


class CoreCatalog:
    NAME_WEIGHT = 8.        # a whole title or text against the points of ``facts``
    FACT_WEIGHT = .03       # a point of ``facts`` against a whole title or text, where cards are ranked by those
    LEAST = 4.              # with less than this a card is not worth a look at its artwork

    def __init__(self, cards_by_language: Dict[str, Iterable]):
        self.by_name: Dict[str, Card] = {}
        self.by_id: Dict[int, Card] = {}
        self.codes: Dict[str, Card] = {}
        self._places: Dict[Tuple[str, str], List[Card]] = {}      # set and number -> the cards printed there
        self._sets: Set[str] = set()
        facts: Dict[int, Facts] = {}
        languages = sorted(cards_by_language, key=lambda lang: (lang.lower() != "en", lang))
        titles: Dict[str, List[Tuple[Card, str]]] = defaultdict(list)
        vocabulary: Dict[str, int] = {}
        pairs_word, pairs_doc = array("i"), array("i")
        self._docs: List[Tuple[Card, str]] = []
        for name in languages:
            language = {"ES": "SP"}.get(name.upper(), name.upper())       # as printed in the set code
            for record in cards_by_language[name]:
                card = self.by_id.get(record.id)
                if card is None:
                    key = normalize_card_name(record.name) or str(record.id)
                    card = self.by_name.get(key)
                    if card is None:
                        card = self.by_name[key] = Card(name=record.name)
                    self.by_id[record.id] = card
                    card.ids.append(record.id)
                self._add_printings(card, record)
                facts.setdefault(id(card), facts_of(record))
                card.names.add(fold(record.name))
                if any(kind in (record.type or "").lower() for kind in ("spell", "trap")):
                    card.text_starts.add(fold((record.desc or "")[:80]))
                title = normalize_card_name(record.name)
                if len(title) >= 3:
                    titles[title].append((card, language))
                document = len(self._docs)
                self._docs.append((card, language))
                for word in dict.fromkeys(words(record.desc)):
                    pairs_word.append(vocabulary.setdefault(word, len(vocabulary)))
                    pairs_doc.append(document)
        self._titles = dict(titles)
        self._title_keys = [key for key in self._titles if len(key) >= 5]
        self._index_text(vocabulary, pairs_word, pairs_doc)
        self._cards = list(self.by_name.values())
        self._position = {id(card): position for position, card in enumerate(self._cards)}
        self._facts = FactIndex([facts[id(card)] for card in self._cards],
                                {place: {self._position[id(card)] for card in cards} for place, cards in self._places.items()},
                                {number: self._position[id(card)] for number, card in self.by_id.items()})

    def _add_printings(self, card: Card, record) -> None:
        card.link = card.link or "link" in (record.type or "").lower()
        card.pendulum = card.pendulum or "pendulum" in (record.type or "").lower()
        for image in record.card_images or ():
            if image.id not in card.images:
                card.images.append(image.id)
                card.owners[image.id] = record.id
        for entry in record.card_sets or ():
            code = (entry.set_code or "").strip().upper()
            if not code:
                continue
            printing = Printing(record.id, code, _rarity(entry.set_rarity), entry.image_id, entry.variant_id,
                                bool(_NO_FIRST.search(f"{getattr(entry, 'set_name', None)} {entry.set_rarity}")))
            known = card.printings.setdefault(code, [])
            if not any((p.rarity, p.image_id) == (printing.rarity, printing.image_id) for p in known):
                known.append(printing)
            self.codes.setdefault(code, card)
            place = _place_in_set(code)
            if place:
                self._sets.add(place[0])
                if not any(one is card for one in self._places.setdefault(place, [])):
                    self._places[place].append(card)
        if record.id not in card.images and not record.card_images:
            card.images.append(record.id)

    def cannot_be_on(self, code: str, card: Card) -> bool:
        """Whether this code, in any language, is printed on other cards only, or there is no such set.

        A number that is missing in a known set is a gap in the catalogue: it can stand on any card.
        """
        if code in card.printings:
            return False
        place = _place_in_set(code)
        return place is None or place[0] not in self._sets or self.is_on_another(code, card)

    def is_on_another(self, code: str, card: Card) -> bool:
        """Whether exactly this code, in any language, is printed on other cards and not on this one."""
        cards = self._places.get(_place_in_set(code) or ("", ""), ())
        return bool(cards) and not any(one is card for one in cards)

    def _index_text(self, vocabulary, pairs_word, pairs_doc) -> None:
        self._vocabulary = vocabulary
        word, doc = np.frombuffer(pairs_word, np.int32), np.frombuffer(pairs_doc, np.int32)
        order = np.argsort(word, kind="stable") if len(word) else np.zeros(0, int)
        self._postings = doc[order].copy() if len(doc) else np.zeros(0, np.int32)
        counts = np.bincount(word, minlength=len(vocabulary)) if len(word) else np.zeros(0, int)
        self._starts = np.concatenate([[0], np.cumsum(counts)]).astype(np.int64)
        total = max(1, len(self._docs))
        self._weights = np.array([math.log(total / c) if c else 0. for c in counts], np.float32)
        squares = np.zeros(total, np.float64)
        if len(word):
            np.add.at(squares, doc, self._weights[word].astype(np.float64) ** 2)
        self._norms = np.sqrt(np.maximum(squares, 1e-9))

    def _text_scores(self, lines: Sequence[str]) -> Dict[int, float]:
        known = sorted({self._vocabulary[w] for w in words(" ".join(lines)) if w in self._vocabulary})
        if len(known) < 3:
            return {}
        scores = np.zeros(len(self._docs))
        norm = 0.
        for index in known:
            weight = float(self._weights[index]) ** 2
            norm += weight
            scores[self._postings[self._starts[index]:self._starts[index + 1]]] += weight
        scores /= self._norms * math.sqrt(max(norm, 1e-9))
        best = np.argpartition(-scores, min(12, len(scores) - 1))[:12]
        return {int(i): round(float(scores[i]), 6) for i in sorted(best) if scores[i] >= .15}

    def identify(self, lines: Sequence[str], limit: int = 5, headings: Sequence[str] = ()) -> List[NameMatch]:
        """Rank cards for the lines of one full read. Uses title, effect text and passcode.

        ``headings`` are the lines at the top of the picture, where a title is expected.
        """
        title_scores: Dict[Tuple[int, str], Tuple[float, Card, str]] = {}
        top = {normalize_card_name(line) for line in headings}
        in_place, used = set(), set()

        def add(key, score, read):
            if score >= .85:
                used.add(read)      # one line is one piece of evidence: a title is not text as well
            for card, language in self._titles[key]:
                slot = id(card), language
                if score > title_scores.get(slot, (0.,))[0]:
                    title_scores[slot] = score, card, language
                    (in_place.add if read in top else in_place.discard)(slot)

        # In the order of the lines, never in that of a set: the same picture must always give the same answer.
        keys = [k for k in dict.fromkeys(normalize_card_name(line) for line in lines if len(line) <= 70) if len(k) >= 5]
        exact = [key for key in keys if key in self._titles]
        for key in exact:
            add(key, 1., key)
        # Similar names are only worth a search when no line is a name as printed.
        for key in () if exact else keys:
            for title, score, _ in process.extract(key, self._title_keys, scorer=fuzz.ratio,
                                                   score_cutoff=76, limit=3):
                add(title, score / 100, key)
        text_scores: Dict[Tuple[int, str], Tuple[float, Card, str]] = {}
        for document, score in self._text_scores([x for x in lines if normalize_card_name(x) not in used]).items():
            card, language = self._docs[document]
            slot = id(card), language
            if score > text_scores.get(slot, (0.,))[0]:
                text_scores[slot] = score, card, language
        numbers = {int(n) for n in re.findall(r"(?<!\d)\d{8}(?!\d)", " ".join(lines))}
        passcodes = {id(self.by_id[n]): self.by_id[n] for n in numbers if n in self.by_id}

        best: Dict[int, NameMatch] = {}
        slots = set(title_scores) | set(text_scores) | {(key, "") for key in passcodes}
        for slot in sorted(slots, key=lambda slot: (not slot[1], slot[1] != "EN", slot[1])):
            title, text = title_scores.get(slot), text_scores.get(slot)
            card = (title or text or (0, passcodes.get(slot[0])))[1]
            match = NameMatch(card, title[0] if title else 0., text[0] if text else 0.,
                              slot[0] in passcodes, slot[1] or "EN", slot in in_place)
            old = best.get(slot[0])
            if old is None or match.score > old.score:
                best[slot[0]] = match
            elif match.score == old.score and slot[1] and old.language != "EN":
                best[slot[0]] = replace(old, tied=True)     # English comes first: other records often have its text
        facts = self._facts.score(lines) if best else ()
        found = [replace(match, facts=float(facts[self._position[slot]])) for slot, match in best.items()]
        return sorted(found, key=lambda m: (-m.score - self.FACT_WEIGHT * m.facts, m.card.name))[:limit]

    def shortlist(self, lines: Sequence[str], limit: int = 12) -> List[Card]:
        """Cards that fit what was read of a damaged title, the text, the facts and the codes. The artwork must decide."""
        scores = self._facts.score(lines)
        titles, texts = np.zeros(len(scores), np.float32), np.zeros(len(scores), np.float32)
        for line in lines[:8]:
            key = normalize_card_name(line)
            if not 6 <= len(key) <= 60:
                continue
            for scorer, cutoff in ((fuzz.partial_ratio, 75), (fuzz.ratio, 60)):
                for title, score, _ in process.extract(key, self._title_keys, scorer=scorer, score_cutoff=cutoff,
                                                       limit=40):
                    rank = score / 100 * min(1., len(key) / max(6, .5 * len(title)))
                    for card, _ in self._titles[title]:
                        position = self._position[id(card)]
                        titles[position] = max(titles[position], rank)
        for document, score in self._text_scores(lines).items():
            position = self._position[id(self._docs[document][0])]
            texts[position] = max(texts[position], score)
        scores += self.NAME_WEIGHT * (titles + texts)
        best = np.argsort(-scores, kind="stable")[:limit]
        return [self._cards[position] for position in best if scores[position] >= self.LEAST]
