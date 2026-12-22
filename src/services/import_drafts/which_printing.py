"""What a Cardmarket order leaves open about a printing although the catalog names just one. Then the row stays a question.

* One card number, several artworks: the catalog rarely says which picture a printing shows.
* Early sets (LOB, SDK) exist without letters in the code (LOB-005) and later with them (LOB-EN005), at very different
  prices. If the catalog lists only the one without letters, the other is offered too, marked as not in the catalog.

``(V.2 - Common)`` in a name counts Cardmarket's versions of a card in a set. In which order is known nowhere, so the number
only shows that there are several; it never decides, and stands beside the question.
"""

from __future__ import annotations

import re
from typing import Dict, List, Set

from src.core.utils import LANGUAGE_TO_LEGACY_REGION_MAP, generate_variant_id
from src.services.import_drafts.model import MAX_ALTERNATIVES, Printing, Row
from src.services.importers.models import normalize_language
from src.services.importers.resolver import VariantResolver

_ENDING = re.compile(r"-(25TH|KR|JP|AE|CN|TC|SC)$", re.IGNORECASE)
_ANNIVERSARY = "25th anniversary edition"
_CODE = re.compile(r"^([A-Z0-9]+)-([A-Z]*)(\d+)$")


def ask_again(rows: List[Row], resolver: VariantResolver) -> None:
    """Go over the rows that found one printing, and ask where another one fits as well."""
    versions: Dict[str, Set[str]] = {}
    for row in rows:
        if row.printing is not None and row.version_hint:
            versions.setdefault(row.printing.variant_id, set()).add(row.version_hint)
    for row in rows:
        if row.kind != "card" or row.printing is None:
            continue
        pictures, codes = _artworks(row.printing, resolver), _codes(row.printing, row.language or "EN", resolver)
        named = versions.get(row.printing.variant_id, set())
        ending = _ENDING.search(row.code or "")
        if ending:
            continue  # asked by ``of_ending``
        if len(pictures) > 1 or len(codes) > 1:
            found = [_as(row.printing, code, picture) for code in codes for picture in pictures]
            row.problem = (f"There are {len(pictures)} artworks of this card, and the document does not say which; choose yours." if len(codes) == 1 else
                           f"This number exists without letters and with them ({', '.join(codes)}), and the document does not say which; look at the card."
                           + (f" There are also {len(pictures)} artworks." if len(pictures) > 1 else ""))
        elif len(named) > 1:
            found = [row.printing]
            row.problem = f"The document has {len(named)} versions of this card ({', '.join(sorted(named))}), the catalog knows one; choose the printing."
        else:
            if row.version_hint and len({p.rarity for p in _of_number(row.printing, resolver)}) < 2:
                row.notes.append(f"The document says {row.version_hint}, so Cardmarket has several versions of it; the catalog knows only this one.")
            continue
        row.printing, row.alternatives, row.alternatives_total = None, found[:MAX_ALTERNATIVES], len(found)


def of_ending(row: Row, number: str, resolver: VariantResolver) -> None:
    """``DCR-25TH`` and ``IOC-KR``: the ending names an edition of its own, which the codes of the catalog rarely tell apart."""
    ending = _ENDING.search(row.code or "")
    if ending is None:
        return
    prefix, region = (row.code or "").upper()[:ending.start()], ending[1].upper()
    if row.printing is not None and row.printing.set_code.upper().startswith(f"{prefix}-{region}"):
        return  # its own code
    from src.services.import_drafts.reader import printings

    card = resolver._lookup_card_by_id(row.printing.card_id) if row.printing else resolver._lookup_by_normalized_name(row.name)
    here = [p for p in printings(resolver, card) if (code := _CODE.match(p.set_code.upper())) and (code[1], code[3]) == (prefix, number.upper())]
    if not here:
        if not row.problem:
            row.printing, row.problem = None, f"The document says {row.code}; choose the printing."
        return
    if region == "25TH":
        # Its codes have letters, but the first edition of Europe had them too, so this only sets the order.
        here.sort(key=lambda p: (_ANNIVERSARY not in p.set_name.lower(), len(p.set_code.partition("-")[2]) == len(number)))
        row.problem = (f"The document says {row.code}: the reprint of 2023 for the 25th anniversary, not the first edition. "
                       "Its codes have letters after the hyphen. Which of these is your card?")
    else:
        own = {p.rarity: _as(p, f"{prefix}-{region}{number}", p.image_id) for p in here}  # type: ignore[arg-type]
        here = list(own.values())  # the others are in another language, so none of them is right
        row.problem = (f"The document says {row.code}, and the catalog does not list that printing. "
                       f"If your card shows {here[0].set_code}, keep it with that code and its language; otherwise choose another.")
    row.printing, row.alternatives, row.alternatives_total = None, here[:MAX_ALTERNATIVES], len(here)


def _as(printing: Printing, code: str, picture: int) -> Printing:
    if (code, picture) == (printing.set_code, printing.image_id):
        return printing
    return printing.model_copy(update={"set_code": code, "image_id": picture, "in_catalog": code == printing.set_code,
                                       "variant_id": generate_variant_id(printing.card_id, code, printing.rarity, picture)})


def _of_number(printing: Printing, resolver: VariantResolver) -> List[Printing]:
    from src.services.import_drafts.reader import printings

    own = _CODE.match(printing.set_code.upper())
    if own is None:
        return [printing]
    return [p for p in printings(resolver, resolver._lookup_card_by_id(printing.card_id))
            if (code := _CODE.match(p.set_code.upper())) and (code[1], code[3]) == (own[1], own[3])]


def _artworks(printing: Printing, resolver: VariantResolver) -> List[int]:
    """The pictures this printing can show; one if the catalog says which. The first one says nothing: the catalog enters it
    for every printing whose picture it does not know."""
    card = resolver._lookup_card_by_id(printing.card_id)
    said = {s.image_id for s in card.card_sets if s.set_code == printing.set_code and s.set_rarity == printing.rarity} if card else set()
    images = [image.id for image in (card.card_images or [])] if card else []
    if len(images) < 2 or said - {None, images[0]}:
        return [printing.image_id]  # type: ignore[list-item]
    return list(dict.fromkeys([printing.image_id or images[0], *images]))


def _codes(printing: Printing, language: str, resolver: VariantResolver) -> List[str]:
    """The code, and for one without letters those with them that the catalog may lack."""
    own = _CODE.match(printing.set_code.upper())
    if own is None or own[2]:
        return [printing.set_code]  # one without letters would have been found with it
    letters = resolver.letters_of_set(own[1])
    language = normalize_language(language)
    if language == "EN" and not letters - {0}:
        return [printing.set_code]  # no card of this set has any
    legacy = LANGUAGE_TO_LEGACY_REGION_MAP.get(language)
    more = [f"{own[1]}-{language}{own[3]}"] if 2 in letters or 1 not in letters else []
    if legacy and (1 in letters or 2 not in letters):  # sets of that time had one letter: LOB-G005
        more.append(f"{own[1]}-{legacy}{own[3]}")
    # LOB-E022 can be another card than LOB-022: Europe counted differently.
    return [printing.set_code, *(code for code in more if not resolver._lookup_by_exact_set_code(code))]
