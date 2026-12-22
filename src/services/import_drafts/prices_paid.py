"""What was paid for the cards of an order, in the price history: marked as a purchase, so no market price and no value of a
collection is ever made from it. The points come with the import and go with its undo."""

from __future__ import annotations

from typing import Any, Dict, Iterable, List

from src.services.import_drafts.model import Draft
from src.services.import_drafts.plan import RowPlan
from src.services.ledger.money import format_amount

STORE = "purchase_prices"


def points(draft: Draft, rows: Iterable[RowPlan], purchase_id: str) -> List[Dict[str, Any]]:
    """One point per card row with a price, at the day of the order. Copies that never came were not bought."""
    order = draft.order
    return [{"subject": {"kind": "variant", "card_id": p.row.printing.card_id, "variant_id": p.row.printing.variant_id},
             "source": "cardmarket-purchase" if order.platform.strip().lower() == "cardmarket" else "purchase", "price_type": "purchase",
             "currency": order.currency, "observed_at": order.date, "price": float(format_amount(p.row.unit_amount, order.currency)),
             "condition": p.row.condition or "Near Mint", "language": p.row.language or "EN", "first_edition": p.row.first_edition,
             "extra": {"order_id": purchase_id, "seller": order.seller, "quantity": p.row.arrived, "line": p.row.id}}
            for p in rows if p.row.kind == "card" and p.row.printing is not None and p.row.unit_amount and p.row.arrived]


def follow(history: Any, data: Dict[str, Any]) -> List[str]:
    """Write the points of a purchase, or take them back. Safe to repeat."""
    if "add" in data:
        refused = history.add_points(data["add"], summary="Purchase prices of an import")["rejected"]
        return [f"{len(refused)} purchase prices are not in the price history: {refused[0]['error']}. Everything else is saved."] if refused else []
    history.remove_order_points(data["purchase_id"], reason="Import undone")
    return []
