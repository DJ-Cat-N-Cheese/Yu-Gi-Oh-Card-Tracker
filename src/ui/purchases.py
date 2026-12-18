"""Purchases page (#573): orders with filters and totals; delete asks about the cards."""

from __future__ import annotations

from typing import Any, Dict, Optional

from nicegui import background_tasks, ui

from src.core.audit import audit
from src.core.persistence import persistence
from src.services.async_utils import io_bound
from src.services.pricing_service import pricing_service
from src.services.purchase_import import delete_order_with_cards
from src.services.purchases_service import PLATFORMS, purchases_service
from src.ui.theme import page_header

PLATFORM_LABELS = {"cardmarket": "Cardmarket", "tcgplayer": "TCGplayer", "local-store": "Local store",
                   "trade": "Trade", "other": "Other"}


def _money(value: Optional[float], currency: str) -> str:
    return f"{(value or 0):,.2f} {currency}"


def purchases_page(order_id: Optional[str] = None) -> None:
    filters: Dict[str, Any] = {"platform": None, "q": "", "since": "", "until": "", "order": order_id}

    page_header("Purchases", "Orders from Cardmarket imports and other purchases, with totals and cost basis.")

    with ui.row().classes("w-full items-end gap-3 flex-wrap"):
        ui.select({None: "All platforms", **PLATFORM_LABELS}, label="Platform", value=None,
                  on_change=lambda e: (filters.update(platform=e.value), render_orders.refresh())
                  ).props("dark outlined dense").classes("min-w-[160px]")
        ui.input("Search seller, order, card", on_change=lambda e: (filters.update(q=e.value or ""), render_orders.refresh())
                 ).props("dark outlined dense clearable debounce=300").classes("min-w-[220px]")
        ui.input("From (YYYY-MM-DD)", on_change=lambda e: (filters.update(since=e.value or ""), render_orders.refresh())
                 ).props("dark outlined dense debounce=500").classes("w-[160px]")
        ui.input("To (YYYY-MM-DD)", on_change=lambda e: (filters.update(until=e.value or ""), render_orders.refresh())
                 ).props("dark outlined dense debounce=500").classes("w-[160px]")
        ui.link("Import a Cardmarket order", "/import").classes("text-sm ml-auto")

    async def confirm_delete(order) -> None:
        linked = sum(i.quantity for i in order.items if i.collection and i.added_to_collection)
        with ui.dialog() as dialog, ui.card().classes("p-5 max-w-lg"):
            ui.label(f"Delete order {order.external_order_id or order.id}?").classes("text-lg font-bold")
            if linked:
                ui.label(f"This order added {linked} card(s) to your collection. Keep them or remove them too?"
                         ).classes("text-sm")
            elif order.status == "undone":
                ui.label("The import of this order was undone, so it owns no cards; only the order record is "
                         "removed and your cards stay.").classes("text-sm")
            else:
                ui.label("This order did not add cards to a collection (or they were already there); only the "
                         "order record is removed and your cards stay.").classes("text-sm")

            async def do_delete(remove_cards: bool) -> None:
                dialog.close()

                def work():
                    op = "Delete purchase order and its cards" if remove_cards else "Delete purchase order, keep cards"
                    with audit.batch(op):
                        return delete_order_with_cards(purchases_service, persistence, order.id, remove_cards=remove_cards,
                                                       history=pricing_service.history)

                try:
                    result = await io_bound(work)
                except Exception as exc:  # pragma: no cover - surfaced to the user
                    ui.notify(f"Could not delete the order: {exc}", type="negative")
                    return
                removed = sum(result["cards_removed"].values())
                ui.notify(f"Order deleted; {removed} card(s) removed." if remove_cards else "Order deleted; cards kept.",
                          type="positive")
                render_orders.refresh()

            with ui.row().classes("w-full justify-end gap-2 mt-4 flex-wrap"):
                ui.button("Cancel", on_click=dialog.close).props("flat")
                ui.button("Delete order, keep cards", on_click=lambda: do_delete(False)).props("outline color=warning")
                if linked:
                    ui.button("Delete order and remove cards", on_click=lambda: do_delete(True)).props("color=negative")
        dialog.open()

    container = ui.column().classes("w-full gap-0").props('data-testid="purchase-orders"')

    class _Render:
        @staticmethod
        def refresh() -> None:
            background_tasks.create(load_orders(), name="purchases-reload")

    render_orders = _Render

    async def load_orders() -> None:
        try:
            await _render_into()
        except Exception as exc:  # pragma: no cover - surfaced to the user
            container.clear()
            with container:
                ui.label(f"Could not load purchases: {exc}").classes("text-sm text-red-300")

    async def _render_into() -> None:
        if filters["order"]:  # opened from a card's purchase history: show that one order
            orders = [o for o in await io_bound(purchases_service.list_orders) if o.id == filters["order"]]
            summary = await io_bound(purchases_service.spend_summary)
            container.clear()
            with container:
                with ui.row().classes("items-center gap-2 mt-3"):
                    ui.label("Showing one order.").classes("text-sm text-gray-300")
                    ui.button("Show all orders", on_click=lambda: (filters.update(order=None), render_orders.refresh())
                              ).props("flat dense no-caps")
                _render(orders, {"orders": len(orders), "per_currency": {}}, expanded=True)
            return
        orders = await io_bound(purchases_service.list_orders, platform=filters["platform"], query=filters["q"] or None,
                                since=filters["since"] or None, until=filters["until"] or None)
        summary = await io_bound(purchases_service.spend_summary, platform=filters["platform"],
                                 since=filters["since"] or None, until=filters["until"] or None)
        q = (filters["q"] or "").strip().lower()
        if q:  # the summary has no text filter: total the listed orders instead
            per_currency: Dict[str, Dict[str, float]] = {}
            for order in orders:
                bucket = per_currency.setdefault(order.currency, {"orders": 0, "items": 0, "total": 0.0})
                bucket["orders"] += 1
                bucket["items"] += sum(i.quantity for i in order.items)
                bucket["total"] = round(bucket["total"] + order.public()["total"], 2)
            summary = {"orders": len(orders), "per_currency": per_currency}

        container.clear()
        with container:
            _render(orders, summary)

    def _render(orders, summary, expanded: bool = False) -> None:
        with ui.row().classes("w-full gap-4 flex-wrap mt-4").props('data-testid="purchase-totals"'):
            with ui.card().classes("oy-metric-card p-4 min-w-[160px]"):
                ui.label("Orders").classes("oy-label")
                ui.label(str(summary["orders"])).classes("oy-stat text-white")
            for currency, bucket in sorted(summary["per_currency"].items()):
                with ui.card().classes("oy-metric-card p-4 min-w-[200px]"):
                    ui.label(f"Spent ({currency})").classes("oy-label")
                    ui.label(_money(bucket["total"], currency)).classes("oy-stat text-white")
                    ui.label(f"{bucket['items']} item(s) in {bucket['orders']} order(s)").classes("text-xs oy-text-faint")

        if not orders:
            ui.label("No purchases match these filters. Import a Cardmarket order from Import Tools to record one."
                     ).classes("text-sm text-gray-400 mt-4")
            return

        for order in orders:
            data = order.public()
            title = f"{order.order_date or 'No date'} · {PLATFORM_LABELS.get(order.platform, order.platform)}"
            if order.seller:
                title += f" · {order.seller}"
            caption = f"Order {order.external_order_id or order.id} · {data['item_count']} item(s) · {_money(data['total'], order.currency)}"
            if order.status == "undone":
                caption += " · import undone"
            with ui.expansion(title, caption=caption, value=expanded).classes("w-full bg-gray-900 border border-gray-700 rounded mt-2"):
                rows = [{
                    "card": i.card_name or i.product_name, "printing": " · ".join(
                        x for x in (i.set_code, i.rarity, i.condition, i.language, "1st Ed" if i.first_edition else None) if x),
                    "qty": i.quantity, "unit": _money(i.unit_price, order.currency),
                    "line": _money(i.line_total, order.currency),
                    "linked": i.collection or "—",
                } for i in order.items]
                cols = [{"name": k, "label": lbl, "field": k, "align": "left"} for k, lbl in (
                    ("card", "Item"), ("printing", "Printing"), ("qty", "Qty"), ("unit", "Unit price"),
                    ("line", "Line total"), ("linked", "Collection"))]
                ui.table(columns=cols, rows=rows).props("dark dense flat").classes("w-full")
                with ui.row().classes("w-full items-center gap-4 mt-2 text-sm flex-wrap"):
                    ui.label(f"Items {_money(data['items_total'], order.currency)}")
                    ui.label(f"Shipping {_money(order.shipping, order.currency)}")
                    ui.label(f"Fees {_money(order.fees, order.currency)}")
                    ui.label(f"Total {_money(data['total'], order.currency)}").classes("font-bold")
                    if order.received_date:
                        ui.label(f"Received {order.received_date}")
                    if order.notes:
                        ui.label(order.notes).classes("text-gray-400")
                    ui.button("Delete…", icon="delete", on_click=lambda o=order: confirm_delete(o)
                              ).props("flat dense color=negative").classes("ml-auto")

    ui.timer(0.05, load_orders, once=True)


__all__ = ["purchases_page", "PLATFORMS"]
