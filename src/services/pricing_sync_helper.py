"""
Pure-Python Pricing Sync & Import Helper for DB Editor.

Wraps PricingService to provide structured, non-blocking sync results across:
  - YGOPRODeck API / local DB cache refresh (non-403)
  - Cardmarket Price Guide JSON / CSV import (with optional products catalog join)
  - Local saved HTML / JSON / CSV pricing file import
  - Direct Cardmarket URL fetch with structured HTTP 403 / Cloudflare fallback guidance

Zero NiceGUI or heavy ML imports so it runs cleanly in lightweight CI.
"""

from __future__ import annotations

import asyncio
import html
from typing import Any, Dict, List, Optional, Sequence

from pydantic import BaseModel, Field

from src.services.pricing_service import PricingFetchResult, PricingService


SOURCE_YGOPRODECK = "ygoprodeck"
SOURCE_PRICE_GUIDE = "cardmarket_price_guide"
SOURCE_LOCAL_FILE = "local_file"
SOURCE_CARDMARKET_URL = "cardmarket_url"

CARDMARKET_403_FALLBACK_ACTIONS: List[str] = [
    "Switch to YGOPRODeck Price Sync (reliable, non-403)",
    "Import Cardmarket Price Guide JSON (price_guide_6.json + optional products_singles_6.json)",
    "Upload a locally saved Cardmarket HTML, JSON, or CSV price file",
]


def format_price_update_results_html(results: Sequence[Dict[str, Any]], max_rows: int = 100) -> str:
    """Renders escaped HTML rows for DB Editor auto-update pricing results (XSS-safe)."""
    if not results:
        return '<div class="text-gray-400">Waiting to start...</div>'
    rows: List[str] = []
    for res in reversed(list(results)[-max_rows:]):
        status = str(res.get("status", ""))
        color = (
            "text-green-400"
            if status == "Updated"
            else "text-yellow-400"
            if status == "Skipped"
            else "text-red-400"
        )
        safe_name = html.escape(str(res.get("name", "")), quote=True)
        safe_status = html.escape(status, quote=True)
        safe_reason = html.escape(str(res.get("reason", "")), quote=True)
        rows.append(f"<div class='{color}'>{safe_name}: {safe_status} ({safe_reason})</div>")
    return "".join(rows)


class PricingSyncOutcome(BaseModel):
    """Structured outcome returned by PricingSyncHelper for DB Editor UI rendering."""

    ok: bool = False
    source: str = ""
    updated_variants: int = 0
    matched: int = 0
    unmatched: int = 0
    unmatched_rows: List[Dict[str, Any]] = Field(default_factory=list)  # the first ones, with the reason
    unknown_currency: int = 0  # rows without a currency; nobody said that they are euros
    columns: List[str] = Field(default_factory=list)  # of the first of these rows
    unknown_day: Optional[str] = None  # a date in the file whose form is not certain
    page: Optional[Dict[str, Any]] = None  # of a product page: its printing and its address
    skipped_variants: int = 0
    snapshot_date: str = ""
    status_code: Optional[int] = None
    error_code: Optional[str] = None
    is_cardmarket_403: bool = False
    message: str = ""
    fallback_actions: List[str] = Field(default_factory=list)
    errors: List[str] = Field(default_factory=list)


def _left_out(result: Dict[str, Any]) -> str:
    """Names a few of the prices that were left out."""
    names = [" ".join(filter(None, (r["name"], r["set_code"], r["rarity"]))) or f"row {r['row']}"
             for r in (result.get("unmatched_rows") or [])[:3]]
    return f" Left out: {', '.join(names)}{' and others' if result.get('unmatched', 0) > 3 else ''}." if names else ""


class PricingSyncHelper:
    """Stateless helper orchestrating PricingService calls for DB Editor UI."""

    @staticmethod
    def sync_from_ygoprodeck(
        pricing_service: PricingService,
        ygo_service: Any,
        *,
        language: str = "en",
        snapshot_date: Optional[str] = None,
        cards: Optional[List[Any]] = None,
        overwrite: bool = True,
    ) -> PricingSyncOutcome:
        result = pricing_service.refresh_prices_from_ygoprodeck(
            ygo_service=ygo_service,
            language=language,
            snapshot_date=snapshot_date,
            cards=cards,
            overwrite=overwrite,
        )
        updated = int(result.get("updated_variants", 0))
        skipped = int(result.get("skipped_variants", 0))
        snap = str(result.get("snapshot_date", ""))
        return PricingSyncOutcome(
            ok=True,
            source=SOURCE_YGOPRODECK,
            updated_variants=updated,
            matched=updated,
            skipped_variants=skipped,
            snapshot_date=snap,
            message=(
                f"YGOPRODeck sync complete ({snap}): updated {updated} variant(s)"
                + (f", skipped {skipped}." if skipped else ".")
            ),
        )

    @staticmethod
    def import_price_guide(
        pricing_service: PricingService,
        file_content: bytes,
        filename: str,
        ygo_service: Any,
        *,
        products_catalog: Optional[bytes] = None,
        snapshot_date: Optional[str] = None,
    ) -> PricingSyncOutcome:
        result = pricing_service.import_cardmarket_price_guide(
            file_content,
            ygo_service=ygo_service,
            products_catalog=products_catalog,
            snapshot_date=snapshot_date,
            filename=filename,
        )
        errors = list(result.get("errors") or [])
        matched = int(result.get("matched", 0))
        unmatched = int(result.get("unmatched", 0))
        updated = int(result.get("updated_variants", 0))
        snap = str(result.get("snapshot_date", ""))
        ok = len(errors) == 0 and (matched > 0 or unmatched == 0)
        msg = (
            f"Price Guide '{filename}' ({snap}): updated {updated} variant(s), {unmatched} unmatched.{_left_out(result)}"
            if not errors
            else f"Price Guide '{filename}' failed: {errors[0]}"
        )
        return PricingSyncOutcome(
            ok=ok,
            source=SOURCE_PRICE_GUIDE,
            updated_variants=updated,
            matched=matched,
            unmatched=unmatched,
            unmatched_rows=list(result.get("unmatched_rows") or []),
            snapshot_date=snap,
            message=msg,
            errors=errors,
        )

    @staticmethod
    def import_local_file(
        pricing_service: PricingService,
        file_content: bytes,
        filename: str,
        ygo_service: Any,
        *,
        products_catalog: Optional[bytes] = None,
        snapshot_date: Optional[str] = None,
        save_daily: bool = True,
        save_offers: bool = True,
        currency: Optional[str] = None,
    ) -> PricingSyncOutcome:
        result = pricing_service.import_local_pricing_file(
            file_content,
            filename=filename,
            ygo_service=ygo_service,
            products_catalog=products_catalog,
            snapshot_date=snapshot_date,
            save_daily=save_daily,
            save_offers=save_offers,
            currency=currency,
        )
        errors = list(result.get("errors") or [])
        matched = int(result.get("matched", 0))
        unmatched = int(result.get("unmatched", 0))
        updated = int(result.get("updated_variants", 0))
        snap = str(result.get("snapshot_date", ""))
        ok = len(errors) == 0 and updated > 0
        msg = (
            f"Imported '{filename}' ({snap}): updated {updated} variant(s).{_left_out(result)}"
            if ok
            else (errors[0] if errors else f"No variants updated from '{filename}'.")
        )
        return PricingSyncOutcome(
            ok=ok,
            source=SOURCE_LOCAL_FILE,
            updated_variants=updated,
            matched=matched,
            unmatched=unmatched,
            unmatched_rows=list(result.get("unmatched_rows") or []),
            snapshot_date=snap,
            message=msg,
            errors=errors,
            unknown_currency=int(result.get("unknown_currency") or 0),
            columns=result.get("columns") or [],
            unknown_day=result.get("unknown_day"),
            page=result.get("page"),
        )

    @staticmethod
    def classify_fetch_result(fetch_res: PricingFetchResult) -> PricingSyncOutcome:
        """Converts a PricingFetchResult into an actionable PricingSyncOutcome."""
        is_403 = (
            fetch_res.status_code == 403
            or fetch_res.error_code in ("HTTP_403_BLOCKED", "CLOUDFLARE_CHALLENGE")
        )
        if fetch_res.ok:
            return PricingSyncOutcome(
                ok=True,
                source=SOURCE_CARDMARKET_URL,
                status_code=fetch_res.status_code,
                message=fetch_res.message or "Fetched Cardmarket HTML successfully.",
            )

        if is_403:
            return PricingSyncOutcome(
                ok=False,
                source=SOURCE_CARDMARKET_URL,
                status_code=fetch_res.status_code or 403,
                error_code=fetch_res.error_code or "HTTP_403_BLOCKED",
                is_cardmarket_403=True,
                message=(
                    fetch_res.message
                    or "Cardmarket returned HTTP 403 Forbidden (bot/Cloudflare protection). "
                    "Use YGOPRODeck Price Sync or import Cardmarket Price Guide JSON instead."
                ),
                fallback_actions=list(CARDMARKET_403_FALLBACK_ACTIONS),
                errors=[fetch_res.message or "HTTP 403 Forbidden"],
            )

        return PricingSyncOutcome(
            ok=False,
            source=SOURCE_CARDMARKET_URL,
            status_code=fetch_res.status_code,
            error_code=fetch_res.error_code or "FETCH_ERROR",
            is_cardmarket_403=False,
            message=fetch_res.message or "Failed to fetch pricing URL.",
            fallback_actions=list(CARDMARKET_403_FALLBACK_ACTIONS),
            errors=[fetch_res.message or "Fetch failed"],
        )

    @staticmethod
    async def fetch_and_import_url(
        pricing_service: PricingService,
        url: str,
        ygo_service: Any,
        *,
        snapshot_date: Optional[str] = None,
        save_daily: bool = True,
        save_offers: bool = True,
    ) -> PricingSyncOutcome:
        """
        Fetches a Cardmarket URL asynchronously and offloads HTML parsing, variant
        resolution, and disk persistence via asyncio.to_thread so the event loop
        never blocks. Surfaces structured HTTP 403 fallback guidance if blocked.
        """
        fetch_res = await pricing_service.fetch_html_from_url(url)
        if not fetch_res.ok:
            return PricingSyncHelper.classify_fetch_result(fetch_res)

        def _parse_resolve_and_save() -> Dict[str, Any]:
            parsed = pricing_service.parse_cardmarket_html(fetch_res.html)
            if "url" not in parsed.get("card_info", {}):
                parsed.setdefault("card_info", {})["url"] = url

            card_id, variant_id, candidates = pricing_service.resolve_card_variant(parsed, ygo_service)
            if not card_id or not variant_id:
                return {
                    "ok": False,
                    "candidates_count": len(candidates),
                }

            pricing_service.save_pricing_data(
                card_id=card_id,
                variant_id=variant_id,
                html_date=snapshot_date or "",
                parsed_data=parsed,
                save_daily=save_daily,
                save_offers=save_offers,
                ygo_service=None,
            )
            return {
                "ok": True,
                "card_id": card_id,
                "variant_id": variant_id,
                "cm_url": parsed.get("card_info", {}).get("url"),
            }

        work = await asyncio.to_thread(_parse_resolve_and_save)
        if not work["ok"]:
            return PricingSyncOutcome(
                ok=False,
                source=SOURCE_CARDMARKET_URL,
                status_code=fetch_res.status_code,
                unmatched=1,
                message=(
                    f"Fetched URL but could not uniquely resolve variant "
                    f"({work['candidates_count']} candidate(s))."
                ),
                errors=["Ambiguous or unmatched variant from URL HTML"],
            )

        # Schedule optional cardmarket_url DB update on the running event loop
        if ygo_service is not None and work.get("cm_url") and hasattr(pricing_service, "_update_cardmarket_url"):
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(
                    pricing_service._update_cardmarket_url(
                        str(work["card_id"]),
                        str(work["variant_id"]),
                        str(work["cm_url"]),
                        ygo_service,
                    )
                )
            except RuntimeError:
                pass

        return PricingSyncOutcome(
            ok=True,
            source=SOURCE_CARDMARKET_URL,
            status_code=fetch_res.status_code,
            updated_variants=1,
            matched=1,
            snapshot_date=snapshot_date or "",
            message=f"Imported pricing from URL for card {work['card_id']} ({work['variant_id']}).",
        )
