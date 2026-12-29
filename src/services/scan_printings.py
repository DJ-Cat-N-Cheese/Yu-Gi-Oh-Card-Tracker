"""Which printings an unclear card can be, and whether a chosen one exists.

A choice is always a whole printing (card, set code, rarity, artwork) from the catalog, never put together
from parts. Its ``id`` is made from its content, so an answer means the same printing even if the catalog
changed between showing and answering.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from src.core.utils import REGION_TO_LANGUAGE_MAP, _parse_set_code, language_of_code, transform_set_code
from src.services.scanner.finish_evidence import concrete_rarity

Cards = Dict[str, List[Any]]


@dataclass(frozen=True)
class Printing:
    card_id: int
    name: str
    set_code: str
    rarity: str
    image_id: Optional[int] = None
    variant_id: Optional[str] = None
    set_name: str = ""
    source: str = "catalog"  # "region": the code of another region of this printing; "saved": from the scan itself; "said": a person says it exists

    @property
    def id(self) -> str:
        key = "|".join(str(part) for part in (self.card_id, self.set_code, self.rarity, self.image_id, self.variant_id))
        return hashlib.sha256(key.encode()).hexdigest()[:16]

    def public(self) -> Dict[str, Any]:
        return {"id": self.id, **asdict(self)}


def code_of(text: Optional[str]) -> str:
    return (text or "").strip().upper()


_PRINTED = re.compile(r"[A-Z0-9]{2,6}-(?=[A-Z0-9]*\d)[A-Z]{0,4}\d{1,4}[A-Z]?")
_JOINED = re.compile(r"([A-Z0-9]*?[A-Z][A-Z0-9]*?)((?:AE|DE|EN|ES|FR|IT|JP|KR|PT|SC|SP|TC)\d{3,4}[A-Z]?)|([A-Z]{2,3})(\d{3}[A-Z]?)")


def printed_code(typed: Optional[str]) -> Optional[str]:
    """A set code the catalog does not have, written as on a card: ``ds99 en007`` and ``DS99EN007`` are DS99-EN007. ``None``:
    it is not clear where the set ends, or it is no set code."""
    code = re.sub(r"[\s\u2010-\u2015\u2212_-]+", "-", (typed or "").strip().upper())
    code = re.sub(r"^([A-Z0-9]+-[A-Z]{1,2})-(?=\d)", r"\1", code)
    if "-" not in code:
        parts = _JOINED.fullmatch(code)
        code = f"{parts[1] or parts[3]}-{parts[2] or parts[4]}" if parts else code
    return code if _PRINTED.fullmatch(code) else None


def _letters(text: Optional[str]) -> str:
    return re.sub(r"[^A-Z0-9]", "", (text or "").upper())


def _family(code: str) -> Optional[Tuple[str, str]]:
    """The same for every region of one printing: LOB-EN001, LOB-DE001, LOB-001."""
    parsed = _parse_set_code(code)
    return (parsed[0], parsed[2]) if parsed else None


def _rank(code: str) -> int:
    """EN before older forms of English, and Asian English last."""
    region = (_parse_set_code(code) or ("", "", ""))[1]
    return 0 if region == "EN" else 2 if region in ("A", "AE") else 1


def same_printing(one: str, other: str) -> bool:
    """The same code, or that of another region."""
    one, other = code_of(one), code_of(other)
    return one == other or (_family(one) is not None and _family(one) == _family(other))


def without_letters(code: str) -> bool:
    """LOB-001, not LOB-EN001."""
    family = _family(code)
    return family is not None and f"{family[0]}-{family[1]}" == code


def is_in(code: str, language: str) -> bool:
    """Do the letters of this code fit the language? Asian English is English, and a code without letters too, as in ``contradiction``."""
    return (language_of_code(code) or "EN") == REGION_TO_LANGUAGE_MAP.get(language, language)


def _unique(printings: Iterable[Printing]) -> List[Printing]:
    return list({printing.id: printing for printing in printings}.values())


class Printings:
    def __init__(self, cards: Callable[[], Cards]) -> None:
        self._cards = cards

    def _records(self, card_id: Optional[int]) -> List[Any]:
        languages = self._cards()
        ordered = [languages[name] for name in sorted(languages, key=lambda name: name != "en")]
        return [card for cards in ordered for card in cards if card.id == card_id] if card_id is not None else []

    def name(self, card_id: Optional[int]) -> Optional[str]:
        return next((card.name for card in self._records(card_id)), None)

    def artworks(self, card_id: Optional[int]) -> List[int]:
        return list(dict.fromkeys(image.id for card in self._records(card_id) for image in card.card_images or ()))

    def of(self, card_id: Optional[int]) -> List[Printing]:
        records = self._records(card_id)
        if not records:
            return []
        name = records[0].name
        return _unique(Printing(card_id, name, code_of(row.set_code), row.set_rarity, row.image_id, row.variant_id, row.set_name or "")
                       for card in records for row in card.card_sets or () if code_of(row.set_code))

    def understood(self, card_id: Optional[int], typed: Optional[str]) -> str:
        """A set code as people type it ("lob en001") as the catalog writes it, if that is clear."""
        code = code_of(typed)
        known = {p.set_code for p in self.of(card_id)}
        fits = {known_code for known_code in known if _letters(known_code) == _letters(code)}
        return code if code in known or len(fits) != 1 else fits.pop()

    def meant(self, code: str) -> Optional[str]:
        """The code with its zeros, if somebody wrote the letter O for one: ``DS23-ENO61``. No printed number has an O before
        a digit. ``None``: nothing speaks against ``code``."""
        known = {code_of(row.set_code) for cards in self._cards().values() for card in cards for row in card.card_sets or ()}
        if code in known:
            return None
        alike = sorted(one for one in known if one.replace("O", "0") == code.replace("O", "0"))
        if alike:
            return alike[0]
        prefix, _, rest = code.partition("-")
        prefixes = {one.partition("-")[0] for one in known}
        if prefix not in prefixes:
            prefix = min((one for one in prefixes if one.replace("O", "0") == prefix.replace("O", "0")), default=prefix)
        fixed = f"{prefix}-{re.sub(r'O+(?=[0-9])', lambda found: '0' * len(found[0]), rest)}"
        return None if fixed == code else fixed

    def lettered(self, card_id: Optional[int], code: str) -> str:
        """``DS11-012`` means DS11-EN012 if the catalog has only that: a code without letters is no printing of its own unless
        the catalog lists it. English first, because that is how the catalog names a printing, the EN code before an older
        form (LOB-E001) and an Asian print last. Any other code stays as it is."""
        if not without_letters(code):
            return code
        known = {p.set_code for p in self.of(card_id)}
        if code in known:
            return code
        sisters = sorted((one for one in known if language_of_code(one) and _family(one) == _family(code)), key=lambda one: (language_of_code(one) != "EN", _rank(one), one))
        return sisters[0] if sisters else code

    def on_copy(self, card_id: int, typed: str, language: str) -> str:
        """The code to store for a copy in this language: as typed, or for a code without letters as :meth:`lettered` means it."""
        code = code_of(typed)
        meant = self.lettered(card_id, code)
        if meant == code:
            return typed
        return meant if is_in(meant, language) else transform_set_code(meant, language)

    def with_code(self, card_id: Optional[int], code: str) -> List[Printing]:
        """The printings under ``code``. The catalog often lists fewer rarities for a regional code than for its
        sisters, so theirs are offered too, marked ``region``."""
        code, every = self.lettered(card_id, code_of(code)), self.of(card_id)
        exact = [p for p in every if p.set_code == code]
        family, known = _family(code), {(p.rarity.casefold(), p.image_id) for p in exact}
        for sister in every:
            if (family and sister.set_code != code and _family(sister.set_code) == family and concrete_rarity(sister.rarity)
                    and (sister.rarity.casefold(), sister.image_id) not in known):
                known.add((sister.rarity.casefold(), sister.image_id))
                exact.append(Printing(sister.card_id, sister.name, code, sister.rarity, sister.image_id, None, sister.set_name, "region"))
        return exact

    def choices(self, card_id: Optional[int], codes: Sequence[str] = (), rarities: Sequence[str] = (),
                image_id: Optional[int] = None) -> List[Printing]:
        """What the scanner thinks possible first; without a readable code every printing of the card."""
        codes = [code_of(code) for code in codes]
        found = _unique(p for code in codes for p in self.with_code(card_id, code)) or self.of(card_id)
        found = [p for p in found if concrete_rarity(p.rarity)]
        order = {rarity.casefold(): place for place, rarity in enumerate(rarities)}
        return sorted(found, key=lambda p: (codes.index(p.set_code) if p.set_code in codes else len(codes),
                                            order.get(p.rarity.casefold(), len(order)), p.image_id != image_id,
                                            p.set_code, p.rarity, p.image_id or 0))

    def find(self, card_id: int, set_code: str, rarity: str, image_id: Optional[int], variant_id: Optional[str], exact: bool = False) -> List[Printing]:
        """The printings that fit. Several: the artwork is not said. ``exact``: a code without letters means no other one."""
        if exact and self.lettered(card_id, code_of(set_code)) != code_of(set_code):
            return []
        fits = [p for p in self.with_code(card_id, set_code) if p.rarity.casefold() == rarity.strip().casefold()]
        if variant_id:
            fits = [p for p in fits if p.variant_id == variant_id]
        if image_id is not None:
            fits = [p for p in fits if p.image_id == image_id] or [p for p in fits if p.image_id is None]
        exact = [p for p in fits if p.source == "catalog"]
        return exact or fits
