"""Deck parsing, ownership against a collection, and export formats.

Shared by the API (and later the MCP server); mirrors the deck builder's
export dialog (YDK, CSV, JSON, Cardmarket wants list) without any UI code.
"""

from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import asdict, dataclass, field
from typing import Dict, Iterable, List, Optional

from src.core.models import ApiCard, Collection, Deck
from src.services.deck_analytics import compute_filtered_owned_map

SECTIONS = ("main", "extra", "side")
MAX_YDK_BYTES = 256 * 1024
MAX_SECTION_CARDS = {"main": 60, "extra": 15, "side": 15}
EXPORT_FORMATS = ("ydk", "csv", "json", "cardmarket")


def parse_ydk(text: str, name: str = "Imported Deck") -> Deck:
    """Parse ``.ydk`` text (``#main``/``#extra``/``!side``) like ``PersistenceManager.load_deck``."""
    if len(text.encode("utf-8")) > MAX_YDK_BYTES:
        raise ValueError("YDK text is too large")
    deck = Deck(name=name)
    section = "main"
    for raw in re.split(r"[\r\n]", text):  # only these end a line in a file; a comment never becomes a card
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            low = line.lower()
            if "main" in low:
                section = "main"
            elif "extra" in low:
                section = "extra"
            elif "side" in low:
                section = "side"
            continue
        if line.startswith("!"):
            if "side" in line.lower():
                section = "side"
            continue
        if line.isdigit():
            getattr(deck, section).append(int(line))
    return deck


def deck_to_ydk(deck: Deck) -> str:
    lines = ["#created by OpenYugi", "#main", *map(str, deck.main), "#extra", *map(str, deck.extra),
             "!side", *map(str, deck.side)]
    return "\n".join(lines) + "\n"


def validate_deck_size(deck: Deck) -> List[str]:
    """Warnings for sections above the play limits (the deck builder warns too, it does not block)."""
    problems = []
    for section, limit in MAX_SECTION_CARDS.items():
        count = len(getattr(deck, section))
        if count > limit:
            problems.append(f"{section} has {count} cards (maximum {limit})")
    return problems


def alt_art_lookup(cards: Iterable[ApiCard]) -> Dict[int, int]:
    """Alternate-art image id -> base card id."""
    lookup: Dict[int, int] = {}
    for card in cards:
        for image in card.card_images or []:
            if image.id is not None and image.id != card.id:
                lookup.setdefault(image.id, card.id)
    return lookup


@dataclass
class OwnershipLine:
    card_id: int
    name: str
    needed: int
    owned: int
    missing: int
    sections: Dict[str, int] = field(default_factory=dict)


@dataclass
class OwnershipReport:
    collection: Optional[str]
    storage: Optional[str]
    total_needed: int
    total_owned: int
    total_missing: int
    complete: bool
    cards: List[OwnershipLine]

    def as_dict(self) -> Dict:
        return asdict(self)


def ownership(
    deck: Deck,
    collection: Optional[Collection],
    cards_by_id: Dict[int, ApiCard],
    alt_art: Dict[int, int],
    *,
    collection_name: Optional[str] = None,
    storage: Optional[str] = None,
) -> OwnershipReport:
    """Owned and missing copies per card (alternate arts count as their base card).

    ``storage`` limits the owned copies to one storage location
    (``"__UNASSIGNED__"`` = entries without one); ``None`` counts all.
    Without a collection everything is missing.
    """
    owned_map = compute_filtered_owned_map(collection, storage, alt_art) if collection else {}
    needed: Dict[int, Dict[str, int]] = {}
    order: List[int] = []
    for section in SECTIONS:
        for card_id in getattr(deck, section):
            base = alt_art.get(card_id, card_id)
            if base not in needed:
                needed[base] = {}
                order.append(base)
            needed[base][section] = needed[base].get(section, 0) + 1
    lines = []
    for base in order:
        total = sum(needed[base].values())
        owned = min(total, owned_map.get(base, 0))
        card = cards_by_id.get(base)
        lines.append(OwnershipLine(
            card_id=base, name=card.name if card else f"Unknown Card ({base})", needed=total,
            owned=owned, missing=total - owned, sections=needed[base],
        ))
    lines.sort(key=lambda line: line.name.lower())
    total_needed = sum(line.needed for line in lines)
    total_owned = sum(line.owned for line in lines)
    return OwnershipReport(
        collection=collection_name, storage=storage, total_needed=total_needed, total_owned=total_owned,
        total_missing=total_needed - total_owned, complete=total_needed == total_owned, cards=lines,
    )


def missing_deck(deck: Deck, report: OwnershipReport, alt_art: Dict[int, int]) -> Deck:
    """The cards of ``deck`` that are not owned, keeping their sections (like the deck builder)."""
    owned_left = {line.card_id: line.owned for line in report.cards}
    result = Deck(name=f"{deck.name}_Missing")
    for section in SECTIONS:
        for card_id in getattr(deck, section):
            base = alt_art.get(card_id, card_id)
            if owned_left.get(base, 0) > 0:
                owned_left[base] -= 1
            else:
                getattr(result, section).append(card_id)
    return result


def export_rows(report: OwnershipReport, scope: str) -> List[Dict]:
    """``[{id, name, quantity}]`` sorted by name; ``scope`` is ``full`` or ``missing``."""
    rows = []
    for line in report.cards:
        quantity = line.needed if scope == "full" else line.missing
        if quantity > 0:
            rows.append({"id": line.card_id, "name": line.name, "quantity": quantity})
    return rows


def rows_to_csv(rows: List[Dict]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n", quoting=csv.QUOTE_NONNUMERIC)
    buffer.write("Card Name,Quantity\n")
    for row in rows:
        writer.writerow([_csv_safe(row["name"]), row["quantity"]])
    return buffer.getvalue()


def _csv_safe(value: str) -> str:
    # Spreadsheet formula injection: a cell starting with =, +, -, @ is quoted as text.
    return f"'{value}" if value[:1] in ("=", "+", "-", "@") else value


def rows_to_json(rows: List[Dict]) -> str:
    return json.dumps(rows, indent=2)


def rows_to_cardmarket(rows: List[Dict]) -> str:
    """Cardmarket wants list: one ``<quantity> <card name>`` line per card."""
    return "\n".join(f"{row['quantity']} {row['name']}" for row in rows) + ("\n" if rows else "")
