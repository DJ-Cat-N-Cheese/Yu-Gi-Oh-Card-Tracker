from __future__ import annotations

import asyncio
import csv
from dataclasses import dataclass
from datetime import datetime
import io
import json
import logging
import os
import re
import tempfile
from typing import Any, Callable, Dict, List, Optional, Tuple, Union

try:
    import aiohttp
except ImportError:
    aiohttp = None  # type: ignore[assignment]

from src.core import audit_snapshots
from src.core.file_locks import lock_for
from src.core.audit import audited
from src.core.utils import generate_variant_id
from src.services import price_page, price_words
from src.services.importers.models import ImportRecord, ResolvedImportItem, parse_price
from src.services.importers.resolver import VariantResolver
from src.services.price_history import PriceHistoryStore
from src.services.sources import app_user_agent, refused_until, remember_refusal

logger = logging.getLogger(__name__)

_CLOUDFLARE_MARKERS = (
    "cf-browser-verification",
    "just a moment...",
    "attention required! | cloudflare",
    "checking your browser before accessing",
    "enable javascript and cookies to continue",
)


@dataclass
class PricingFetchResult:
    """Structured result for remote pricing HTML fetches (explicitly surfaces HTTP 403 / Cloudflare blocks)."""
    ok: bool
    html: str = ""
    status_code: Optional[int] = None
    error_code: Optional[str] = None
    message: str = ""
    url: str = ""

    def __bool__(self) -> bool:
        return self.ok


def _is_cloudflare_block(status_code: Optional[int], headers: Any, body: str) -> bool:
    if headers:
        cf_mitigated = str(headers.get("cf-mitigated", "")).lower()
        if "challenge" in cf_mitigated:
            return True
    body_lower = (body or "").lower()
    if any(marker in body_lower for marker in _CLOUDFLARE_MARKERS):
        return True
    return False


def _extract_snapshot_date(raw_date: Optional[str]) -> str:
    return (raw_date and price_words.day_of(raw_date)) or datetime.now().strftime("%Y-%m-%d")


def _history_path_for(daily_pricing_file: str) -> str:
    directory = os.path.dirname(daily_pricing_file) or "."
    stem = os.path.splitext(os.path.basename(daily_pricing_file))[0]
    name = "price_history.json" if stem == "daily_card_pricing" else f"{stem}.price_history.json"
    return os.path.join(directory, name)


MAX_UNMATCHED_ROWS = 200


class PricingService:
    def __init__(
        self,
        daily_pricing_file: str = "data/prices/daily_card_pricing.json",
        offers_pricing_file: str = "data/prices/cardmarket_offers_pricing.json",
    ):
        self.daily_pricing_file = daily_pricing_file
        self.offers_pricing_file = offers_pricing_file

        # Price history (#574) is the store of record. The legacy files are imported
        # into it once and kept untouched as a backup; ``daily_pricing`` and
        # ``offers_pricing`` are read-only views in the legacy shape for the UI.
        self.history = PriceHistoryStore(
            path=_history_path_for(daily_pricing_file),
            legacy_daily_path=daily_pricing_file,
            legacy_offers_path=offers_pricing_file,
        )
        self._daily_view: Optional[Dict[str, Any]] = None
        self._offers_view: Optional[Dict[str, Any]] = None
        self._view_meta: Optional[Dict[Any, Dict[str, Any]]] = None
        self._view_names: Any = None
        self._card_view: Optional[Dict[str, Dict[str, Any]]] = None
        self.history.add_listener(self._invalidate_views)

        # Reusable VariantResolver cache keyed by ygo_service instance id
        self._resolver_cache_id: Optional[int] = None
        self._resolver: Optional[VariantResolver] = None
        # Cardmarket's product number -> (card id, variant id) of its printings, if somebody knows them.
        self.printings_of: Optional[Callable[[Any], List[Tuple[str, str]]]] = None

    def _invalidate_views(self) -> None:
        self._daily_view = None
        self._offers_view = None
        self._view_meta = None
        self._card_view = None

    @property
    def daily_pricing(self) -> Dict[str, Any]:
        """``{card_id: {variant_id: {"cardmarket": {date: EUR price}}}}`` built from price history."""
        names = self.history.names_stamp()
        if self._daily_view is None or self._view_names != names:
            self._daily_view, self._view_meta = self.history.market_view()
            self._view_names = names
        return self._daily_view

    def market_price_info(self, card_id: Any, variant_id: Any) -> Optional[Dict[str, Any]]:
        """Date, source and price of the newest market value the screens show for a printing.

        D4: the newest printing-level EUR market point; only when the printing has none,
        the newest card-level EUR market point (YGOPRODeck's Cardmarket price), marked
        ``card_level``. Card-level prices are never stored on printings.
        """
        view = self.daily_pricing  # also builds the source metadata
        if variant_id is not None:
            variant_id = self.history.printing(card_id, str(variant_id))
            days = ((view.get(str(card_id)) or {}).get(str(variant_id)) or {}).get("cardmarket") or {}
            if days:
                day = max(days)
                meta = (self._view_meta or {}).get((str(card_id), str(variant_id))) or {}
                return {"source": meta.get("source", ""), "rank": meta.get("rank"), **meta,
                        "date": day, "price": days[day]}
        if getattr(self, "_card_view", None) is None:
            self._card_view = self.history.card_market_view()
        return self._card_view.get(str(card_id))

    def market_price(self, card_id: Any, variant_id: Any) -> Optional[float]:
        """The EUR market value the screens show for a printing (see :meth:`market_price_info`)."""
        info = self.market_price_info(card_id, variant_id)
        if info is None:
            return None
        try:
            return float(info["price"])
        except (TypeError, ValueError):
            return None

    @staticmethod
    def describe_market_source(info: Optional[Dict[str, Any]]) -> str:
        if not info or not info.get("source"):
            return f"{info['date']}" if info and info.get("date") else ""
        labels = {"legacy-daily": "price history (imported)", "cardmarket-chart": "Cardmarket chart",
                  "cardmarket-priceguide": "Cardmarket price guide", "cardmarket-offer": "lowest Cardmarket offer",
                  "ygoprodeck-cardmarket": "YGOPRODeck (Cardmarket price)", "manual": "manual entry"}
        source = info["source"]
        label = labels.get(source) or (f"agent {source.split(':', 1)[1]}" if source.startswith("agent:") else source)
        if info.get("card_level"):
            return f"{label}, card-level (no price for this printing), {info['date']}"
        return f"{label}, {info['date']}"

    @daily_pricing.setter
    def daily_pricing(self, value: Dict[str, Any]) -> None:  # tests substitute a fixed view
        self._daily_view = value
        self._view_meta = {}
        self._card_view = {}

    @property
    def offers_pricing(self) -> Dict[str, Any]:
        if self._offers_view is None:
            self._offers_view = self.history.legacy_offers_view()
        return self._offers_view

    @offers_pricing.setter
    def offers_pricing(self, value: Dict[str, Any]) -> None:
        self._offers_view = value

    def _get_resolver(self, ygo_service: Any) -> VariantResolver:
        svc_id = id(ygo_service)
        if self._resolver is None or self._resolver_cache_id != svc_id:
            self._resolver = VariantResolver(ygo_service)
            self._resolver_cache_id = svc_id
        return self._resolver

    def _load_json(self, path: str) -> Dict:
        if os.path.exists(path):
            try:
                with open(path, "r", encoding='utf-8') as f:
                    return json.load(f)
            except Exception as e:
                logger.error(f"Error loading {path}: {e}")
        return {}

    def _save_json(self, path: str, data: Dict):
        with lock_for(path):
            self._save_json_locked(path, data)

    def _save_json_locked(self, path: str, data: Dict):
        before = audit_snapshots.read_json_document(path)
        abs_path = os.path.abspath(path)
        directory = os.path.dirname(abs_path) or "."
        tmp_path: Optional[str] = None
        try:
            os.makedirs(directory, exist_ok=True)
            fd, tmp_path = tempfile.mkstemp(prefix=".openyugi-pricing-", suffix=".tmp", dir=directory)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, abs_path)
            tmp_path = None
            audit_snapshots.record_document_change(
                "price", os.path.splitext(os.path.basename(path))[0], before, data, depth=3,
            )
        except Exception as e:
            logger.error(f"Error saving {path}: {e}")
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError as cleanup_err:
                    logger.warning(f"Failed to remove temporary pricing file {tmp_path}: {cleanup_err}")

    async def fetch_html_from_url(self, url: str) -> PricingFetchResult:
        """
        Fetch HTML from a pricing URL, explicitly detecting HTTP 403 / Cloudflare blocks
        and returning a structured PricingFetchResult instead of silently returning ''.
        """
        if aiohttp is None:
            return PricingFetchResult(
                ok=False,
                error_code="DEPENDENCY_MISSING",
                message="aiohttp is not installed; use local Price Guide JSON/HTML import or YGOPRODeck price refresh.",
                url=url,
            )

        headers = {'User-Agent': app_user_agent()}
        until = await asyncio.to_thread(refused_until, url)
        if until:
            return PricingFetchResult(
                ok=False, status_code=403, error_code="HTTP_403_BLOCKED", url=url,
                message=(f"This site refused the app and is not asked again before {until}. "
                         "Use Cardmarket Price Guide JSON import, local saved HTML files, or YGOPRODeck price refresh instead."),
            )
        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(url, headers=headers) as response:
                    status = getattr(response, "status", None)
                    resp_headers = getattr(response, "headers", {}) or {}
                    body = await response.text()

                    if status in (401, 403) or _is_cloudflare_block(status, resp_headers, body):
                        await asyncio.to_thread(remember_refusal, url, status or 403)
                        is_cf = _is_cloudflare_block(status, resp_headers, body)
                        err_code = "CLOUDFLARE_CHALLENGE" if is_cf else "HTTP_403_BLOCKED"
                        msg = (
                            f"Cardmarket blocked direct HTML scraping (HTTP {status or 403} / {err_code}). "
                            "Use Cardmarket Price Guide JSON import, local saved HTML files, or YGOPRODeck price refresh instead."
                        )
                        logger.warning(f"{msg} URL={url}")
                        return PricingFetchResult(
                            ok=False,
                            html="",
                            status_code=status or 403,
                            error_code=err_code,
                            message=msg,
                            url=url,
                        )

                    if status is not None and status >= 400:
                        msg = f"HTTP {status} error while fetching {url}"
                        logger.error(msg)
                        return PricingFetchResult(
                            ok=False,
                            html="",
                            status_code=status,
                            error_code="HTTP_ERROR",
                            message=msg,
                            url=url,
                        )

                    if not body or not body.strip():
                        return PricingFetchResult(
                            ok=False,
                            html="",
                            status_code=status,
                            error_code="EMPTY_RESPONSE",
                            message=f"Received empty HTML response from {url}",
                            url=url,
                        )

                    return PricingFetchResult(
                        ok=True,
                        html=body,
                        status_code=status or 200,
                        error_code=None,
                        message="OK",
                        url=url,
                    )
        except Exception as e:
            msg = f"Failed to fetch url {url}: {e}"
            logger.error(msg)
            return PricingFetchResult(
                ok=False,
                html="",
                status_code=None,
                error_code="NETWORK_ERROR",
                message=msg,
                url=url,
            )

    def parse_cardmarket_html(self, html_text: str) -> Dict[str, Any]:
        """Parses Cardmarket HTML to extract prices, offers and card info. For pages of others: ``price_page.PageReader``."""
        return price_page.parse(html_text)

    def _infer_target_set_code(self, parsed_info: Dict[str, Any], ygo_service: Any) -> str:
        """Infer a full set code using the shared O(1) VariantResolver."""
        return self._get_resolver(ygo_service).infer_pricing_set_code(parsed_info)

    def resolve_card_variant(
        self, parsed_info: Dict[str, Any], ygo_service: Any
    ) -> Tuple[Optional[str], Optional[str], List[Any]]:
        """
        Resolve a Cardmarket parsed_info dict to (card_id, variant_id, candidates_list)
        via the shared O(1) VariantResolver (eliminates duplicate O(N) _cards_cache scans).
        """
        return self._get_resolver(ygo_service).resolve_pricing_variant(parsed_info)

    def _load_products_catalog(
        self, products_catalog: Optional[Union[str, bytes, Dict[str, Any], List[Dict[str, Any]]]]
    ) -> Dict[int, Dict[str, Any]]:
        if products_catalog is None:
            return {}
        raw_obj: Any = products_catalog
        if isinstance(products_catalog, str) and os.path.exists(products_catalog):
            with open(products_catalog, "r", encoding="utf-8") as f:
                raw_obj = json.load(f)
        elif isinstance(products_catalog, (bytes, bytearray)):
            raw_obj = json.loads(price_words.decode(bytes(products_catalog)))
        elif isinstance(products_catalog, str):
            raw_obj = json.loads(products_catalog)

        by_product_id: Dict[int, Dict[str, Any]] = {}
        if isinstance(raw_obj, dict):
            if "products" in raw_obj and isinstance(raw_obj["products"], list):
                items = raw_obj["products"]
            else:
                # Direct idProduct -> metadata dict
                for k, v in raw_obj.items():
                    if isinstance(v, dict):
                        try:
                            by_product_id[int(k)] = v
                        except (TypeError, ValueError):
                            pass
                return by_product_id
        elif isinstance(raw_obj, list):
            items = raw_obj
        else:
            return {}

        for item in items:
            if not isinstance(item, dict):
                continue
            pid = item.get("idProduct") or item.get("product_id") or item.get("id")
            if pid is not None:
                try:
                    by_product_id[int(pid)] = item
                except (TypeError, ValueError):
                    continue
        return by_product_id

    @audited("Cardmarket price guide import", source="import")
    def import_cardmarket_price_guide(
        self,
        source: Union[str, bytes, Dict[str, Any], List[Dict[str, Any]]],
        ygo_service: Any,
        products_catalog: Optional[Union[str, bytes, Dict[str, Any], List[Dict[str, Any]]]] = None,
        snapshot_date: Optional[str] = None,
        filename: str = "",
        currency: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Non-403 Cardmarket Price Guide JSON / CSV sync (harmonized with #495).
        Supports official Cardmarket price_guide_6.json exports (optionally joined with
        products_singles_6.json) as well as flat JSON or CSV price guide exports.

        Only euros are saved. ``currency``: what a person said about rows that do not name one; without it they are
        left out and counted in ``unknown_currency``. ``unknown_day`` is a date whose form is not certain.
        """
        resolver = self._get_resolver(ygo_service)
        try:
            catalog = self._load_products_catalog(products_catalog)
        except (json.JSONDecodeError, ValueError, OSError) as exc:
            return {
                "matched": 0,
                "unmatched": 0,
                "updated_variants": 0,
                "errors": [f"Failed to parse products catalog: {exc}"],
                "snapshot_date": _extract_snapshot_date(snapshot_date),
                "source": filename or "cardmarket_price_guide",
            }

        entries: List[Dict[str, Any]] = []
        created_at: Any = None
        of_file: Any = None  # the currency
        from_cardmarket = False
        source_label = filename or "cardmarket_price_guide"

        raw_text: Optional[str] = None
        parsed_obj: Any = None

        if isinstance(source, (dict, list)):
            parsed_obj = source
        elif isinstance(source, (bytes, bytearray)):
            raw_text = price_words.decode(bytes(source))
        elif isinstance(source, str):
            if os.path.exists(source):
                source_label = os.path.basename(source)
                try:
                    with open(source, "r", encoding="utf-8-sig") as f:
                        raw_text = f.read()
                except OSError as exc:
                    return {
                        "matched": 0,
                        "unmatched": 0,
                        "updated_variants": 0,
                        "errors": [f"Failed to read price guide file: {exc}"],
                        "snapshot_date": _extract_snapshot_date(snapshot_date),
                        "source": source_label,
                    }
            else:
                raw_text = source

        if parsed_obj is None and raw_text is not None:
            stripped = raw_text.strip()
            if stripped.startswith("{") or stripped.startswith("["):
                try:
                    parsed_obj = json.loads(stripped)
                except (json.JSONDecodeError, ValueError) as exc:
                    return {
                        "matched": 0,
                        "unmatched": 0,
                        "updated_variants": 0,
                        "errors": [f"Invalid JSON price guide: {exc}"],
                        "snapshot_date": _extract_snapshot_date(snapshot_date),
                        "source": source_label,
                    }
            else:
                # CSV price guide
                first_line = stripped.splitlines()[0] if stripped.splitlines() else ""
                delim = ";" if first_line.count(";") > first_line.count(",") else ","
                reader = csv.DictReader(io.StringIO(stripped), delimiter=delim)
                entries = [dict(row) for row in reader]

        if parsed_obj is not None:
            if isinstance(parsed_obj, dict):
                created_at = parsed_obj.get("createdAt") or parsed_obj.get("date")
                of_file = parsed_obj.get("currency")
                from_cardmarket = isinstance(parsed_obj.get("priceGuides"), list)
                if isinstance(parsed_obj.get("priceGuides"), list):
                    entries = parsed_obj["priceGuides"]
                elif isinstance(parsed_obj.get("prices"), list):
                    entries = parsed_obj["prices"]
                elif isinstance(parsed_obj.get("data"), list):
                    entries = parsed_obj["data"]
                else:
                    return {
                        "matched": 0,
                        "unmatched": 0,
                        "updated_variants": 0,
                        "errors": ["Unrecognized JSON price guide structure (expected 'priceGuides' list)."],
                        "snapshot_date": _extract_snapshot_date(snapshot_date or created_at),
                        "source": source_label,
                    }
            elif isinstance(parsed_obj, list):
                entries = parsed_obj

        iso_date = _extract_snapshot_date(snapshot_date or created_at)
        is_certain = snapshot_date or not created_at or price_words.day_of(created_at)
        unknown_day = None if is_certain else str(created_at)[:40]
        unknown_currency = 0
        columns: List[str] = []  # of the first row without a currency, for the question
        matched = 0
        unmatched = 0
        updated_variants = 0
        errors: List[str] = []
        unmatched_rows: List[Dict[str, Any]] = []
        points: List[Dict[str, Any]] = []

        def left_out(idx: int, reason: str, entry: Dict[str, Any]) -> None:
            if len(unmatched_rows) < MAX_UNMATCHED_ROWS:
                words = {key: str(entry.get(key) or "") for key in ("name", "set_code", "rarity")}
                unmatched_rows.append({"row": idx + 1, **words, "reason": reason})

        for idx, raw_entry in enumerate(entries):
            if not isinstance(raw_entry, dict):
                unmatched += 1
                continue

            price_key, price_val = price_words.price_of(raw_entry)
            if price_key is None or price_val is None:
                unmatched += 1
                left_out(idx, "no price", raw_entry)
                continue
            said = price_words.currency_of(raw_entry, price_key, of_file, from_cardmarket) or currency
            if said != price_words.EURO:
                unmatched += 1
                unknown_currency += said is None
                if said is None and not columns:
                    columns = [str(key).strip()[:40] for key in raw_entry if str(key).strip()][:20]
                left_out(idx, price_words.in_words(said) if said else "Its currency is not known", raw_entry)
                continue
            day, stated = iso_date, None if snapshot_date else price_words.row_day(raw_entry)
            if stated is not None:
                day = price_words.day_of(stated) or iso_date
                if not price_words.day_of(stated):
                    unknown_day = unknown_day or str(stated)[:40]

            meta = dict(raw_entry)
            pid = raw_entry.get("idProduct") or raw_entry.get("product_id")
            if pid is not None:
                try:
                    cat_entry = catalog.get(int(pid))
                    if cat_entry:
                        # Merge catalog metadata without overwriting explicit price fields
                        for k, v in cat_entry.items():
                            meta.setdefault(k, v)
                except (TypeError, ValueError):
                    pass

            # Direct card_id + variant_id shortcut if provided
            direct_card_id = meta.get("card_id")
            direct_variant_id = meta.get("variant_id")
            found: List[Tuple[str, str]] = []
            reason = ""
            about = meta

            if direct_card_id is not None and direct_variant_id:
                if self._is_printing(resolver, direct_card_id, str(direct_variant_id)):
                    found = [(str(direct_card_id), str(direct_variant_id))]
                else:
                    reason = "This printing is not in the card database"
            else:
                set_code = (meta.get("set_code") or meta.get("Set Code") or meta.get("code") or "").strip() or None
                name = (meta.get("name") or meta.get("Name") or meta.get("card_name") or "").strip()[:price_page.MAX_TEXT] or None
                rarity = (meta.get("rarity") or meta.get("Rarity") or "").strip() or None
                set_name = (meta.get("set_name") or meta.get("expansion") or meta.get("Expansion") or "").strip() or None
                number = (meta.get("number") or meta.get("Number") or "").strip() or None

                # Strip Cardmarket "(V.1 - Secret Rare)" suffix from catalog name if present
                if name:
                    if not rarity:
                        r_match = re.search(
                            r"\((?:V\.\d+\s*-\s*)?([^\)]+(?:Rare|Common|Ultra|Ultimate|Ghost|Prismatic))\)",
                            name,
                            re.IGNORECASE,
                        )
                        if r_match:
                            rarity = r_match.group(1).strip()
                    name = re.sub(r"\s*\(V\.\d+(?:\s*-\s*[^\)]+)?\)", "", name).strip()

                record = ImportRecord(
                    source_line=f"price_guide_row:{idx}",
                    row_index=idx,
                    card_id=int(direct_card_id) if direct_card_id is not None and str(direct_card_id).isdigit() else None,
                    name=name,
                    set_code=set_code,
                    set_name=set_name,
                    card_number=number,
                    rarity=rarity,
                    quantity=1,
                )
                about = {"name": name or (f"Product {pid}" if pid is not None else ""), "set_code": set_code or number, "rarity": rarity}
                if pid is not None and not set_code and self.printings_of is not None:
                    found = self.printings_of(pid)  # as the nightly update links them
                if not found:
                    outcome = resolver.resolve_record(record)
                    if isinstance(outcome, ResolvedImportItem) and outcome.variant_id:
                        found = [(str(outcome.card_id), outcome.variant_id)]
                    elif pid is not None and not set_code:
                        reason = "The list does not say which printing it is" if name else "Only a product number. Add Cardmarket's list of products"
                    else:
                        reason = getattr(outcome, "reason", "")

            if found:
                points += ({
                    "subject": {"kind": "variant", "card_id": card_id, "variant_id": variant_id},
                    "source": "cardmarket-priceguide", "currency": "EUR", "price_type": "trend",
                    "observed_at": day, "price": price_val,
                } for card_id, variant_id in found)
                matched += 1
                updated_variants += len(found)
            else:
                unmatched += 1
                left_out(idx, reason, about)

        if points:
            result = self.history.add_points(points, summary=f"Cardmarket price guide import ({len(points)} prices)")
            for rejected in result["rejected"]:
                errors.append(f"Rejected price: {rejected['error']}")

        return {
            "matched": matched,
            "unmatched": unmatched,
            "unmatched_rows": unmatched_rows,  # the first ones: which prices were left out, and why
            "updated_variants": updated_variants,
            "errors": errors,
            "unknown_currency": unknown_currency,
            "columns": columns,
            "unknown_day": unknown_day,
            "snapshot_date": iso_date,
            "source": source_label,
        }

    @staticmethod
    def _is_printing(resolver: VariantResolver, card_id: Any, variant_id: str) -> bool:
        card = resolver._lookup_card_by_id(int(card_id)) if str(card_id).isdecimal() and len(str(card_id)) < 16 else None
        return card is not None and str(card.id) == str(card_id) and any(
            variant_id == (one.variant_id or generate_variant_id(card.id, one.set_code, one.set_rarity, one.image_id, one.set_name))
            for one in card.card_sets or [])

    @audited("Local price file import", source="import")
    def import_local_pricing_file(
        self,
        file_content: bytes,
        filename: str,
        ygo_service: Any,
        products_catalog: Optional[Union[str, bytes, Dict[str, Any], List[Dict[str, Any]]]] = None,
        snapshot_date: Optional[str] = None,
        save_daily: bool = True,
        save_offers: bool = True,
        currency: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Import a local saved Cardmarket HTML file or Price Guide JSON/CSV export."""
        lower = filename.lower()
        if lower.endswith((".json", ".csv")):
            if not save_daily:
                return {
                    "matched": 0,
                    "unmatched": 0,
                    "updated_variants": 0,
                    "errors": [],
                    "snapshot_date": _extract_snapshot_date(snapshot_date),
                    "source": filename,
                }
            return self.import_cardmarket_price_guide(
                file_content,
                ygo_service=ygo_service,
                products_catalog=products_catalog,
                snapshot_date=snapshot_date,
                filename=filename,
                currency=currency,
            )

        html_text = price_words.decode(file_content)
        parsed = self.parse_cardmarket_html(html_text)
        card_id, variant_id, candidates = self.resolve_card_variant(parsed, ygo_service)
        if not card_id or not variant_id:
            return {
                "matched": 0,
                "unmatched": 1,
                "updated_variants": 0,
                "ambiguous_candidates": len(candidates),
                "errors": [f"Could not uniquely resolve variant for {filename}"],
                "snapshot_date": _extract_snapshot_date(snapshot_date),
                "source": filename,
            }

        iso_date = _extract_snapshot_date(snapshot_date)
        self.save_pricing_data(
            card_id=card_id,
            variant_id=variant_id,
            html_date=iso_date,
            parsed_data=parsed,
            save_daily=save_daily,
            save_offers=save_offers,
            ygo_service=None,
        )
        return {
            "matched": 1,
            "unmatched": 0,
            "updated_variants": 1 if (save_daily or save_offers) else 0,
            "errors": [],
            "page": {"card_id": card_id, "variant_id": variant_id, "url": parsed["card_info"].get("url")},
            "snapshot_date": iso_date,
            "source": filename,
        }

    @audited("Price refresh from YGOPRODeck")
    def refresh_prices_from_ygoprodeck(
        self,
        ygo_service: Any,
        language: str = "en",
        snapshot_date: Optional[str] = None,
        cards: Optional[List[Any]] = None,
        overwrite: bool = True,
    ) -> Dict[str, Any]:
        """
        Reliable non-403 fallback: record YGOPRODeck prices with their real source.

        ``card_sets[].set_price`` is a per-printing USD price (``ygoprodeck-setprice``);
        ``card_prices[].cardmarket_price`` (EUR) and ``tcgplayer_price`` (USD) are
        card-level prices (``ygoprodeck-cardmarket`` / ``ygoprodeck-tcgplayer``).
        Before #574 all three were stored as "cardmarket" variant prices.
        ``updated_variants`` still counts the printings that received a price.
        """
        iso_date = _extract_snapshot_date(snapshot_date)
        card_list = cards
        if card_list is None:
            cache = getattr(ygo_service, "_cards_cache", {})
            card_list = cache.get(language, []) if isinstance(cache, dict) else []

        updated = 0
        skipped = 0
        points: List[Dict[str, Any]] = []

        for card in card_list:
            card_id_str = str(card.id)
            has_card_price = False
            if getattr(card, "card_prices", None):
                cp = card.card_prices[0]
                for attr, source, currency in (
                    ("cardmarket_price", "ygoprodeck-cardmarket", "EUR"),
                    ("tcgplayer_price", "ygoprodeck-tcgplayer", "USD"),
                ):
                    p = parse_price(getattr(cp, attr, None))
                    if p is not None and p > 0:
                        has_card_price = True
                        points.append({
                            "subject": {"kind": "card", "card_id": card_id_str},
                            "source": source, "currency": currency, "price_type": "market",
                            "observed_at": iso_date, "price": round(p, 4),
                        })

            default_img = card.card_images[0].id if getattr(card, "card_images", None) else card.id

            for card_set in getattr(card, "card_sets", []):
                set_price = parse_price(getattr(card_set, "set_price", None))
                img_id = card_set.image_id if card_set.image_id is not None else default_img
                var_id = card_set.variant_id or generate_variant_id(
                    card.id, card_set.set_code, card_set.set_rarity, img_id, card_set.set_name
                )
                if set_price is None or set_price <= 0:
                    if has_card_price:
                        updated += 1
                    else:
                        skipped += 1
                    continue
                points.append({
                    "subject": {"kind": "variant", "card_id": card_id_str, "variant_id": var_id},
                    "source": "ygoprodeck-setprice", "currency": "USD", "price_type": "market",
                    "observed_at": iso_date, "price": round(set_price, 4),
                })
                updated += 1

        if points:
            result = self.history.add_points(
                points, summary=f"YGOPRODeck price refresh ({len(points)} prices)", replace_same_day=overwrite,
            )
            skipped += len(result["rejected"])

        return {
            "updated_variants": updated,
            "skipped_variants": skipped,
            "snapshot_date": iso_date,
            "source": "ygoprodeck",
        }

    @audited("Cardmarket price capture")
    def save_pricing_data(
        self,
        card_id: str,
        variant_id: str,
        html_date: str,
        parsed_data: Dict,
        save_daily: bool,
        save_offers: bool,
        ygo_service=None,
    ):
        card_id = str(card_id)

        source_url = (parsed_data.get('card_info') or {}).get('url')
        if save_daily and 'prices' in parsed_data and parsed_data['prices']:
            points = []
            for date_str, price in parsed_data['prices']:
                point = {
                    "subject": {"kind": "variant", "card_id": card_id, "variant_id": variant_id},
                    "source": "cardmarket-chart", "currency": "EUR", "price_type": "avg",
                    "observed_at": date_str, "price": price,
                }
                if source_url:
                    point["source_url"] = source_url
                points.append(point)
            result = self.history.add_points(points, summary="Cardmarket price chart capture")
            for rejected in result["rejected"]:
                logger.warning("Rejected Cardmarket chart price for %s/%s: %s", card_id, variant_id, rejected["error"])

        if save_offers and 'offers' in parsed_data and parsed_data['offers']:
            if not html_date:
                html_date = datetime.now().strftime("%Y-%m-%d")
            self.history.set_offers(card_id, variant_id, html_date, parsed_data['offers'])

        # Update cardmarket_url in the main card database (only when inside a running event loop)
        if ygo_service and variant_id:
            cm_url = parsed_data.get('card_info', {}).get('url')
            if cm_url:
                try:
                    loop = asyncio.get_running_loop()
                    loop.create_task(self._update_cardmarket_url(card_id, variant_id, cm_url, ygo_service))
                except RuntimeError:
                    logger.debug("Skipping async cardmarket_url update: no running event loop")

    async def _update_cardmarket_url(self, card_id: str, variant_id: str, url: str, ygo_service):
        try:
            # Under the catalog write lock, so a concurrent refresh is never reverted.
            if await ygo_service.set_variant_cardmarket_url(int(card_id), variant_id, url, "en"):
                logger.info(f"Updated cardmarket_url for variant {variant_id} of card {card_id}")
        except Exception as e:
            logger.error(f"Failed to update cardmarket_url: {e}")


pricing_service = PricingService()
