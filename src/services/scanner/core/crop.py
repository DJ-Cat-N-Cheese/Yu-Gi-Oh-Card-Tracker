"""Find the exact printing of a finished card picture whose card is known, such as an old saved scan.

One picture is less than a live scan with several. So fewer are certain, and
"not first edition" never is: that needs proof from two pictures.
"""
from dataclasses import asdict, dataclass
from typing import Any, Collection, Dict, List, Optional, Tuple

import numpy as np

from .catalog import code_language
from .rarity import by_likelihood


@dataclass(frozen=True)
class Suggestion:
    """A printing to choose from."""
    variant_id: Optional[str]
    set_code: str                       # as the catalogue lists it
    rarity: str
    image_id: Optional[int]
    owned: bool
    read: bool = False                  # this very code was read; otherwise it is only one of the card's codes


@dataclass(frozen=True)
class CropMatch:
    """``state``: ``certain``, ``open`` (see ``reasons`` and ``suggestions``) or ``other_card``.

    Only ``certain`` may be assigned without a person. The other fields say what was read so far.
    """
    state: str
    reasons: Tuple[str, ...]
    card_id: int
    variant_id: Optional[str]
    set_code: Optional[str]
    rarity: Optional[str]
    language: Optional[str]
    first_edition: Optional[bool]
    image_id: Optional[int]
    read_code: Optional[str]            # clearly printed, but not in the catalogue
    other_name: Optional[str]           # the card the picture shows instead
    suggestions: Tuple[Suggestion, ...]

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def match_crop(session, crop: np.ndarray, card_id: int, owned: Collection[str] = (), limit: int = 6) -> CropMatch:
    """``owned``: variant IDs in the collection. They come first among the suggestions and prove nothing.

    Raises ``ValueError`` for a card the catalogue does not have and for an unusable picture.
    """
    item, other, suggestions = session.match_crop(crop, card_id, set(owned), limit)
    if other is not None:
        return CropMatch("other_card", ("other_card",), card_id, *[None] * 7, other, ())

    def certain(value):
        return value.value if value.state == "certain" else None

    reasons = [name for name, value in (("set_code", item.set_code), ("edition", item.first_edition),
                                        ("rarity", item.rarity), ("language", item.language))
               if value.state != "certain"]
    if item.reason and item.reason not in reasons:
        reasons.insert(0, item.reason)
    state = "certain" if item.state == "ready" and not reasons else "open"
    return CropMatch(state, tuple(reasons), item.card_id or card_id, item.variant_id if state == "certain" else None,
                     certain(item.set_code), certain(item.rarity), certain(item.language), certain(item.first_edition),
                     item.image_id if item.reason not in ("unconfirmed", "no_card", "artwork") else None,
                     item.read_code, None,
                     () if state == "certain" else suggestions)


def suggest(card, item, limit: int, owned: Collection[str] = (), artworks: Collection[int] = (),
            codes_read: Collection[str] = (), language: Optional[str] = None,
            language_read: bool = False) -> Tuple[Suggestion, ...]:
    """The printings of the card that fit best what was read, for a person to choose from: by code, then in the language
    of the effect text, then by the artworks seen, then what the user owns, then how usual the rarity is.
    A ``language`` that is only assumed comes after what the user owns."""
    spellings = card.spellings()
    really = {spellings[code] for code in codes_read if code in spellings}
    # A German card may be listed only with its English code; so that one comes second, before other languages.
    printed = {listed for code, listed in spellings.items() if code_language(code) == language}

    def foreign(code):
        own = code_language(code)
        return 0 if language is None or own in (None, language) else 1 if own == "EN" and code in printed else 2
    if item.set_code.state == "certain":
        read = [spellings[item.set_code.value]]
    else:       # without any reading all codes are equal, and their order says nothing
        options = item.set_code.options if item.set_code.state == "suggested" else ()
        read = list(dict.fromkeys(spellings[code] for code in options))
    found: List[Tuple[tuple, Suggestion]] = []
    for code, printings in card.printings.items():
        if item.set_code.state == "certain" and code not in read:
            continue
        usual = by_likelihood(p.rarity for p in printings if p.rarity)
        for printing in printings:
            mine = printing.variant_id in owned
            rank = (read.index(code) if code in read else len(read), foreign(code) * language_read,
                    bool(artworks) and printing.image_id is not None and printing.image_id not in artworks, not mine, foreign(code),
                    next((i for i, name in enumerate(usual) if name.casefold() == printing.rarity.casefold()), 99),
                    code)
            found.append((rank, Suggestion(printing.variant_id, code, printing.rarity, printing.image_id, mine,
                                            code in really)))
    return tuple(one for _, one in sorted(found, key=lambda pair: pair[0])[:limit])
