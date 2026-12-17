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

from typing import Any, Dict, List, Optional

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


class PricingSyncOutcome(BaseModel):
    """Structured outcome returned by PricingSyncHelper for DB Editor UI rendering."""

    ok: bool = False
    source: str = ""
    updated_variants: int = 0
    matched: int = 0
    unmatched: int = 0
    skipped_variants: int = 0
    snapshot_date: str = ""
    status_code: Optional[int] = None
    error_code: Optional[str] = None
    is_cardmarket_403: bool = False
    message: str = ""
    fallback_actions: List[str] = Field(default_factory=list)
    errors: List[str] = Field(default_factory=list)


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
            f"Price Guide '{filename}' ({snap}): updated {updated} variant(s), {unmatched} unmatched."
            if not errors
            else f"Price Guide '{filename}' failed: {errors[0]}"
        )
        return PricingSyncOutcome(
            ok=ok,
            source=SOURCE_PRICE_GUIDE,
            updated_variants=updated,
            matched=matched,
            unmatched=unmatched,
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
    ) -> PricingSyncOutcome:
        result = pricing_service.import_local_pricing_file(
            file_content,
            filename=filename,
            ygo_service=ygo_service,
            products_catalog=products_catalog,
            snapshot_date=snapshot_date,
        )
        errors = list(result.get("errors") or [])
        matched = int(result.get("matched", 0))
        unmatched = int(result.get("unmatched", 0))
        updated = int(result.get("updated_variants", 0))
        snap = str(result.get("snapshot_date", ""))
        ok = len(errors) == 0 and updated > 0
        msg = (
            f"Imported '{filename}' ({snap}): updated {updated} variant(s)."
            if ok
            else (errors[0] if errors else f"No variants updated from '{filename}'.")
        )
        return PricingSyncOutcome(
            ok=ok,
            source=SOURCE_LOCAL_FILE,
            updated_variants=updated,
            matched=matched,
            unmatched=unmatched,
            snapshot_date=snap,
            message=msg,
            errors=errors,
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
        Fetches a Cardmarket URL asynchronously and surfaces structured HTTP 403
        fallback guidance if blocked instead of crashing or failing silently.
        """
        fetch_res = await pricing_service.fetch_html_from_url(url)
        if not fetch_res.ok:
            return PricingSyncHelper.classify_fetch_result(fetch_res)

        parsed = pricing_service.parse_cardmarket_html(fetch_res.html)
        if "url" not in parsed.get("card_info", {}):
            parsed.setdefault("card_info", {})["url"] = url

        card_id, variant_id, candidates = pricing_service.resolve_card_variant(parsed, ygo_service)
        if not card_id or not variant_id:
            return PricingSyncOutcome(
                ok=False,
                source=SOURCE_CARDMARKET_URL,
                status_code=fetch_res.status_code,
                unmatched=1,
                message=f"Fetched URL but could not uniquely resolve variant ({len(candidates)} candidate(s)).",
                errors=["Ambiguous or unmatched variant from URL HTML"],
            )

        pricing_service.save_pricing_data(
            card_id=card_id,
            variant_id=variant_id,
            html_date=snapshot_date or "",
            parsed_data=parsed,
            save_daily=save_daily,
            save_offers=save_offers,
            ygo_service=ygo_service,
        )
        return PricingSyncOutcome(
            ok=True,
            source=SOURCE_CARDMARKET_URL,
            status_code=fetch_res.status_code,
            updated_variants=1,
            matched=1,
            snapshot_date=snapshot_date or "",
            message=f"Imported pricing from URL for card {card_id} ({variant_id}).",
        )
