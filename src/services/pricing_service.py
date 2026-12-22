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
from typing import Any, Dict, List, Optional, Tuple, Union

try:
    from bs4 import BeautifulSoup
except ImportError:
    BeautifulSoup = None  # type: ignore[assignment]

try:
    import aiohttp
except ImportError:
    aiohttp = None  # type: ignore[assignment]

from src.core import audit_snapshots
from src.core.file_locks import lock_for
from src.core.audit import audited
from src.core.utils import generate_variant_id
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


def _select_price_guide_value(entry: Dict[str, Any]) -> Optional[float]:
    for key in ("trend", "TREND", "avg7", "AVG7", "avg30", "AVG30", "avg", "AVG", "avg1", "AVG1", "low", "LOW", "price", "Price"):
        val = parse_price(entry.get(key))
        if val is not None and val > 0:
            return round(val, 4)
    return None


def _extract_snapshot_date(raw_date: Optional[str]) -> str:
    if not raw_date:
        return datetime.now().strftime("%Y-%m-%d")
    text = str(raw_date).strip()
    m = re.match(r"^(\d{4}-\d{2}-\d{2})", text)
    if m:
        return m.group(1)
    m_eu = re.match(r"^(\d{2})\.(\d{2})\.(\d{4})$", text)
    if m_eu:
        return f"{m_eu.group(3)}-{m_eu.group(2)}-{m_eu.group(1)}"
    return datetime.now().strftime("%Y-%m-%d")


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
        self._card_view: Optional[Dict[str, Dict[str, Any]]] = None
        self.history.add_listener(self._invalidate_views)

        # Reusable VariantResolver cache keyed by ygo_service instance id
        self._resolver_cache_id: Optional[int] = None
        self._resolver: Optional[VariantResolver] = None

    def _invalidate_views(self) -> None:
        self._daily_view = None
        self._offers_view = None
        self._view_meta = None
        self._card_view = None

    @property
    def daily_pricing(self) -> Dict[str, Any]:
        """``{card_id: {variant_id: {"cardmarket": {date: EUR price}}}}`` built from price history."""
        if self._daily_view is None:
            self._daily_view, self._view_meta = self.history.market_view()
        return self._daily_view

    def market_price_info(self, card_id: Any, variant_id: Any) -> Optional[Dict[str, Any]]:
        """Date, source and price of the newest market value the screens show for a printing.

        D4: the newest printing-level EUR market point; only when the printing has none,
        the newest card-level EUR market point (YGOPRODeck's Cardmarket price), marked
        ``card_level``. Card-level prices are never stored on printings.
        """
        view = self.daily_pricing  # also builds the source metadata
        if variant_id is not None:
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
        """Parses Cardmarket HTML to extract prices, offers and card info."""
        data: Dict[str, Any] = {'prices': [], 'offers': [], 'card_info': {}}

        # 1. Prices from chart JS
        script_match = re.search(r'var myLineChart.*?new Chart\([^,]+,\{(.*?)\}\);', html_text, re.DOTALL)
        if script_match:
            chart_data_str = "{" + script_match.group(1) + "}"
            labels_match = re.search(r'"labels":\[(.*?)\]', chart_data_str)
            data_match = re.search(r'"data":\[(.*?)\]', chart_data_str)
            if labels_match and data_match:
                labels = [l.strip('"').strip() for l in labels_match.group(1).split(',')]
                raw_data = data_match.group(1).split(',')
                prices = []
                for d in raw_data:
                    d_clean = d.strip()
                    if d_clean:
                        try:
                            prices.append(float(d_clean))
                        except ValueError:
                            prices.append(0.0)
                    else:
                        prices.append(0.0)

                min_len = min(len(labels), len(prices))
                data['prices'] = list(zip(labels[:min_len], prices[:min_len]))

        # 2. Card info & Offers via BeautifulSoup
        if BeautifulSoup is None:
            logger.warning("beautifulsoup4 is not installed; skipping HTML DOM parsing.")
            return data

        soup = BeautifulSoup(html_text, 'html.parser')

        title_el = soup.select_one('title')
        if title_el:
            data['card_info']['title'] = title_el.text.strip()

        dt_els = soup.select('dl.labeled dt')
        dd_els = soup.select('dl.labeled dd')

        for dt, dd in zip(dt_els, dd_els):
            dt_text = dt.text.strip()
            dd_text = dd.text.strip()

            if dt_text == "Number":
                data['card_info']['number'] = dd_text
            elif dt_text == "Printed in":
                data['card_info']['printed_in'] = dd_text
            elif dt_text == "Rarity":
                svg_el = dd.select_one('svg')
                if svg_el and svg_el.has_attr('data-bs-original-title'):
                    data['card_info']['rarity'] = svg_el['data-bs-original-title']
                elif svg_el and svg_el.has_attr('aria-label'):
                    data['card_info']['rarity'] = svg_el['aria-label']
                else:
                    data['card_info']['rarity'] = dd_text

        if 'rarity' not in data['card_info'] or not data['card_info']['rarity']:
            title = data['card_info'].get('title', '')
            rarity_match = re.search(
                r'\((?:V\.\d+\s*-\s*)?([^\)]+Rare|[^\)]+Ultra|[^\)]+Common|[^\)]+Ghost|[^\)]+Ultimate|[^\)]+Prismatic)\)',
                title,
                re.IGNORECASE,
            )
            if rarity_match:
                data['card_info']['rarity'] = rarity_match.group(1).strip()

        url_match = re.search(r'saved from url=\(\d+\)(https?://[^\s]+)', html_text)
        if url_match:
            data['card_info']['url'] = url_match.group(1).split('-->')[0].strip()

        rows = soup.select('div.article-row')
        for row in rows:
            seller_el = row.select_one('.seller-name a')
            seller_name = seller_el.text.strip() if seller_el else ""

            loc_el = row.select_one('.seller-name .icon[aria-label^="Item location:"]')
            loc = loc_el['aria-label'].replace("Item location: ", "").strip() if loc_el else ""

            cond_el = row.select_one('.article-condition .badge')
            cond = cond_el.text.strip() if cond_el else ""

            first_ed_el = row.select_one('.st_SpecialIcon[aria-label="First Edition"]')
            first_ed = bool(first_ed_el)

            qty_el = row.select_one('.amount-container .item-count')
            qty = int(qty_el.text.strip()) if qty_el and qty_el.text.strip().isdigit() else 1

            comment_el = row.select_one('.product-comments span.text-truncate')
            comment = comment_el.text.strip() if comment_el else ""

            price_el = row.select_one('.price-container .color-primary')
            if not price_el:
                price_el = row.select_one('.mobile-offer-container .color-primary')

            price = 0.0
            if price_el:
                price_str = price_el.text.replace('€', '').replace(',', '.').strip()
                try:
                    price = float(price_str)
                except ValueError:
                    pass

            if seller_name and price > 0:
                data['offers'].append({
                    'seller_name': seller_name,
                    'seller_location': loc,
                    'condition': cond,
                    'first_edition': first_ed,
                    'quantity': qty,
                    'comment': comment,
                    'price': price,
                })

        return data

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
            raw_obj = json.loads(products_catalog.decode("utf-8-sig"))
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
    ) -> Dict[str, Any]:
        """
        Non-403 Cardmarket Price Guide JSON / CSV sync (harmonized with #495).
        Supports official Cardmarket price_guide_6.json exports (optionally joined with
        products_singles_6.json) as well as flat JSON or CSV price guide exports.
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
        created_at: Optional[str] = None
        source_label = filename or "cardmarket_price_guide"

        raw_text: Optional[str] = None
        parsed_obj: Any = None

        if isinstance(source, (dict, list)):
            parsed_obj = source
        elif isinstance(source, (bytes, bytearray)):
            raw_text = source.decode("utf-8-sig", errors="replace")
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

            price_val = _select_price_guide_value(raw_entry)
            if price_val is None:
                unmatched += 1
                left_out(idx, "no price", raw_entry)
                continue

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
            card_id_str: Optional[str] = None
            variant_id_str: Optional[str] = None

            if direct_card_id is not None and direct_variant_id:
                card_id_str = str(direct_card_id)
                variant_id_str = str(direct_variant_id)
            else:
                set_code = (meta.get("set_code") or meta.get("Set Code") or meta.get("code") or "").strip() or None
                name = (meta.get("name") or meta.get("Name") or meta.get("card_name") or "").strip() or None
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
                outcome = resolver.resolve_record(record)
                if isinstance(outcome, ResolvedImportItem):
                    card_id_str = str(outcome.card_id)
                    variant_id_str = outcome.variant_id

            if card_id_str and variant_id_str:
                points.append({
                    "subject": {"kind": "variant", "card_id": card_id_str, "variant_id": variant_id_str},
                    "source": "cardmarket-priceguide", "currency": "EUR", "price_type": "trend",
                    "observed_at": iso_date, "price": price_val,
                })
                matched += 1
                updated_variants += 1
            else:
                unmatched += 1
                left_out(idx, outcome.reason, {"name": name, "set_code": set_code or number, "rarity": rarity})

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
            "snapshot_date": iso_date,
            "source": source_label,
        }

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
            )

        html_text = file_content.decode("utf-8-sig", errors="replace")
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
