"""Prices from files and addresses (PricingSyncHelper), and invented cards other tests use."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional

import pytest

from src.core.models import (
    ApiCard,
    ApiCardImage,
    ApiCardPrice,
    ApiCardSet,
    Collection,
    CollectionCard,
    CollectionEntry,
    CollectionVariant,
    StorageDefinition,
)
from src.core.utils import (
    generate_variant_id,
    normalize_card_name,
    normalize_set_code_format_safe,
)
from src.services.pricing_service import PricingFetchResult, PricingService
from src.services.pricing_sync_helper import (
    PricingSyncHelper,
    SOURCE_CARDMARKET_URL,
    SOURCE_PRICE_GUIDE,
    SOURCE_YGOPRODECK,
    format_price_update_results_html,
)
from src.services.review_queue import ReviewQueueService


class _StubYgoService:
    """Pure-Python O(1)-indexed YgoApiService double for deterministic tests."""

    def __init__(self, cards: List[ApiCard]) -> None:
        self._cards = list(cards)
        self._cards_cache = {"en": list(cards)}
        self._by_id: Dict[int, ApiCard] = {}
        self._by_name: Dict[str, ApiCard] = {}
        self._by_norm_name: Dict[str, ApiCard] = {}
        self._by_passcode: Dict[str, ApiCard] = {}
        self._by_exact_set: Dict[str, List[tuple]] = {}
        self._by_fmt_set: Dict[str, List[tuple]] = {}

        for card in cards:
            self._by_id.setdefault(card.id, card)
            self._by_name.setdefault(card.name.lower(), card)
            norm = normalize_card_name(card.name)
            if norm:
                self._by_norm_name.setdefault(norm, card)
            self._by_passcode.setdefault(f"{card.id:08d}", card)
            for cs in card.card_sets:
                if cs.set_code:
                    exact = cs.set_code.strip().upper()
                    self._by_exact_set.setdefault(exact, []).append((card, cs))
                    fmt = normalize_set_code_format_safe(exact)
                    if fmt:
                        self._by_fmt_set.setdefault(fmt, []).append((card, cs))
                if cs.image_id is not None:
                    self._by_id.setdefault(cs.image_id, card)
            for img in card.card_images:
                self._by_id.setdefault(img.id, card)
                self._by_passcode.setdefault(f"{img.id:08d}", card)

    def get_card(self, card_id: int, language: str = "en") -> Optional[ApiCard]:
        return self._by_id.get(card_id)

    def get_card_index(self, language: str = "en") -> Dict[int, ApiCard]:
        return dict(self._by_id)

    def lookup_card_by_id_or_image(self, card_or_image_id: int, language: str = "en", fallback_languages: bool = True) -> Optional[ApiCard]:
        return self._by_id.get(card_or_image_id)

    def lookup_by_exact_set_code(self, set_code: str, language: str = "en", fallback_languages: bool = True):
        return list(self._by_exact_set.get(set_code.strip().upper(), []))

    def lookup_by_format_safe_set_code(self, set_code: str, language: str = "en", fallback_languages: bool = True):
        key = normalize_set_code_format_safe(set_code)
        return list(self._by_fmt_set.get(key, []))

    def lookup_by_passcode(self, passcode, language: str = "en", fallback_languages: bool = True) -> Optional[ApiCard]:
        raw = str(passcode).strip()
        if not raw.isdigit():
            return None
        return self._by_passcode.get(raw.zfill(8))

    def lookup_by_normalized_name(self, name: str, language: str = "en", fallback_languages: bool = True) -> Optional[ApiCard]:
        if not name:
            return None
        hit = self._by_name.get(name.strip().lower())
        if hit is not None:
            return hit
        norm = normalize_card_name(name)
        return self._by_norm_name.get(norm) if norm else None

    async def load_card_database(self, language: str = "en") -> List[ApiCard]:
        return list(self._cards)


def _sample_cards() -> List[ApiCard]:
    be_id = 89631139
    dm_id = 46986414
    ash_id = 14558127
    return [
        ApiCard(
            id=be_id,
            name="Blue-Eyes White Dragon",
            type="Normal Monster",
            frameType="normal",
            desc="This legendary dragon is a powerful engine of destruction.",
            card_sets=[
                ApiCardSet(
                    set_name="Legend of Blue Eyes White Dragon",
                    set_code="LOB-EN001",
                    set_rarity="Ultra Rare",
                    set_price="25.50",
                    image_id=be_id,
                    variant_id=generate_variant_id(be_id, "LOB-EN001", "Ultra Rare", be_id),
                ),
            ],
            card_images=[ApiCardImage(id=be_id, image_url="u", image_url_small="us")],
            card_prices=[ApiCardPrice(cardmarket_price="22.00", tcgplayer_price="25.00")],
        ),
        ApiCard(
            id=dm_id,
            name="Dark Magician",
            type="Normal Monster",
            frameType="normal",
            desc="The ultimate wizard in terms of attack and defense.",
            card_sets=[
                ApiCardSet(
                    set_name="Legend of Blue Eyes White Dragon",
                    set_code="LOB-EN005",
                    set_rarity="Ultra Rare",
                    set_price="18.00",
                    image_id=dm_id,
                    variant_id=generate_variant_id(dm_id, "LOB-EN005", "Ultra Rare", dm_id),
                ),
            ],
            card_images=[ApiCardImage(id=dm_id, image_url="u", image_url_small="us")],
            card_prices=[ApiCardPrice(cardmarket_price="17.50", tcgplayer_price="18.00")],
        ),
        ApiCard(
            id=ash_id,
            name="Ash Blossom & Joyous Spring",
            type="Tuner Monster",
            frameType="effect",
            desc="When a card or effect is activated...",
            card_sets=[
                ApiCardSet(
                    set_name="25th Anniversary Rarity Collection",
                    set_code="RA01-EN008",
                    set_rarity="Super Rare",
                    set_price="3.25",
                    image_id=ash_id,
                    variant_id=generate_variant_id(ash_id, "RA01-EN008", "Super Rare", ash_id),
                ),
                ApiCardSet(
                    set_name="25th Anniversary Rarity Collection",
                    set_code="RA01-EN008",
                    set_rarity="Ultra Rare",
                    set_price="4.50",
                    image_id=ash_id,
                    variant_id=generate_variant_id(ash_id, "RA01-EN008", "Ultra Rare", ash_id),
                ),
                ApiCardSet(
                    set_name="25th Anniversary Rarity Collection",
                    set_code="RA01-EN008",
                    set_rarity="Secret Rare",
                    set_price="9.00",
                    image_id=ash_id,
                    variant_id=generate_variant_id(ash_id, "RA01-EN008", "Secret Rare", ash_id),
                ),
            ],
            card_images=[ApiCardImage(id=ash_id, image_url="u", image_url_small="us")],
            card_prices=[ApiCardPrice(cardmarket_price="3.10", tcgplayer_price="3.40")],
        ),
    ]


# ----------------------------------------------------------------------
# 1. End-to-End ImportSession: CSV Mapping, Cardmarket, JSON/YAML


# ----------------------------------------------------------------------
# 2. Dry-Run Preview, Metadata-Preserving Commit & Undo Import Rollback


# ----------------------------------------------------------------------
# 3. Strict Guard Against Committing Unresolved Ambiguous Items Silently


# ----------------------------------------------------------------------
# 4. DB Editor Pricing Sync Helper: Cardmarket 403 + YGOPRODeck / Price Guide Fallback
# ----------------------------------------------------------------------


def test_pricing_sync_helper_handles_403_and_fallbacks(tmp_path: Path):
    ygo = _StubYgoService(_sample_cards())
    svc = PricingService(
        daily_pricing_file=str(tmp_path / "daily.json"),
        offers_pricing_file=str(tmp_path / "offers.json"),
    )

    # 1. Cardmarket HTTP 403 / Cloudflare returns structured actionable fallback
    async def _fake_403_fetch(url: str) -> PricingFetchResult:
        return PricingFetchResult(
            ok=False,
            status_code=403,
            error_code="CLOUDFLARE_CHALLENGE",
            message="Cardmarket blocked direct HTML scraping (HTTP 403 / CLOUDFLARE_CHALLENGE).",
            url=url,
        )

    svc.fetch_html_from_url = _fake_403_fetch  # type: ignore[method-assign]
    out_403 = asyncio.run(
        PricingSyncHelper.fetch_and_import_url(
            svc,
            "https://www.cardmarket.com/en/YuGiOh/Products/Singles/LOB/Blue-Eyes",
            ygo,
        )
    )
    assert out_403.ok is False
    assert out_403.source == SOURCE_CARDMARKET_URL
    assert out_403.is_cardmarket_403 is True
    assert out_403.status_code == 403
    assert out_403.error_code == "CLOUDFLARE_CHALLENGE"
    assert len(out_403.fallback_actions) >= 2
    assert any("YGOPRODeck" in a for a in out_403.fallback_actions)
    assert any("Price Guide" in a for a in out_403.fallback_actions)

    # 2. YGOPRODeck fallback sync updates all variants cleanly
    out_ygo = PricingSyncHelper.sync_from_ygoprodeck(
        svc,
        ygo,
        language="en",
        snapshot_date="2026-03-01",
    )
    assert out_ygo.ok is True
    assert out_ygo.source == SOURCE_YGOPRODECK
    assert out_ygo.updated_variants == 5
    assert out_ygo.snapshot_date == "2026-03-01"

    # 3. Cardmarket Price Guide JSON + optional products catalog join
    pg_json = json.dumps({
        "createdAt": "2026-03-05T10:00:00Z",
        "priceGuides": [
            {"idProduct": 1001, "trend": 27.99},
            {"idProduct": 9999, "trend": 1.00},
        ],
    }).encode("utf-8")
    catalog_json = json.dumps({
        "products": [
            {
                "idProduct": 1001,
                "name": "Blue-Eyes White Dragon",
                "set_code": "LOB-EN001",
                "rarity": "Ultra Rare",
            }
        ]
    }).encode("utf-8")
    out_pg = PricingSyncHelper.import_price_guide(
        svc,
        pg_json,
        "price_guide_6.json",
        ygo,
        products_catalog=catalog_json,
    )
    assert out_pg.ok is True
    assert out_pg.source == SOURCE_PRICE_GUIDE
    assert out_pg.updated_variants == 1
    assert out_pg.unmatched == 1
    assert out_pg.snapshot_date == "2026-03-05"
    be_vid = generate_variant_id(89631139, "LOB-EN001", "Ultra Rare", 89631139)
    assert svc.daily_pricing["89631139"][be_vid]["cardmarket"]["2026-03-05"] == 27.99


# ----------------------------------------------------------------------
# 5. Lightweight CI Purity Check
# ----------------------------------------------------------------------


def test_the_pricing_helper_needs_no_scanner():
    """Service layer modules must import cleanly with heavy ML libs blocked."""
    code = """
import sys
blocked = ['cv2', 'scipy', 'torch', 'ultralytics', 'easyocr', 'doctr', 'langdetect']
for mod in blocked:
    sys.modules[mod] = None

import src.services.pricing_sync_helper
import src.services.importers
print('PURE_OK')
"""
    repo_root = str(Path(__file__).resolve().parents[1])
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Purity check failed: {proc.stderr}"
    assert "PURE_OK" in proc.stdout


# ----------------------------------------------------------------------
# 6. Round 2 Regression Tests (R1-01 through R1-05)
# ----------------------------------------------------------------------


def test_r1_03_auto_update_results_html_escapes_xss_payloads():
    rendered = format_price_update_results_html([
        {
            "name": "<script>alert('xss')</script>",
            "status": "Error",
            "reason": "<img src=x onerror=alert(2)>",
        }
    ])
    assert "<script>" not in rendered
    assert "<img " not in rendered
    assert "&lt;script&gt;alert(&#x27;xss&#x27;)&lt;/script&gt;" in rendered
    assert "&lt;img src=x onerror=alert(2)&gt;" in rendered


def test_r1_04_fetch_and_import_url_offloads_to_thread_and_local_file_honors_flags(tmp_path: Path):
    import threading

    ygo = _StubYgoService(_sample_cards())
    svc = PricingService(
        daily_pricing_file=str(tmp_path / "daily.json"),
        offers_pricing_file=str(tmp_path / "offers.json"),
    )

    sample_html = (
        "<html><head><title>Blue-Eyes White Dragon (LOB-EN001) | Cardmarket</title></head>"
        "<body>"
        "<dl class='labeled'><dt>Number</dt><dd>001</dd>"
        "<dt>Printed in</dt><dd>Legend of Blue Eyes White Dragon</dd>"
        "<dt>Rarity</dt><dd>Ultra Rare</dd></dl>"
        "<div class='article-row'>"
        "<div class='seller-name'><a>TestSeller</a></div>"
        "<div class='article-condition'><span class='badge'>NM</span></div>"
        "<div class='amount-container'><span class='item-count'>1</span></div>"
        "<div class='price-container'><span class='color-primary'>25,00 €</span></div>"
        "</div>"
        "<script>var myLineChart = new Chart(ctx,{\"labels\":[\"01.03.2026\"],\"data\":[25.0]});</script>"
        "</body></html>"
    )

    # 1. Verify import_local_file honors save_daily=True, save_offers=False
    out_daily_only = PricingSyncHelper.import_local_file(
        svc,
        sample_html.encode("utf-8"),
        "be.html",
        ygo,
        snapshot_date="2026-03-01",
        save_daily=True,
        save_offers=False,
    )
    assert out_daily_only.ok is True
    assert "89631139" in svc.daily_pricing
    assert "89631139" not in svc.offers_pricing

    # 2. Verify import_local_file honors save_daily=False, save_offers=True
    svc2 = PricingService(
        daily_pricing_file=str(tmp_path / "daily2.json"),
        offers_pricing_file=str(tmp_path / "offers2.json"),
    )
    out_offers_only = PricingSyncHelper.import_local_file(
        svc2,
        sample_html.encode("utf-8"),
        "be.html",
        ygo,
        snapshot_date="2026-03-01",
        save_daily=False,
        save_offers=True,
    )
    assert out_offers_only.ok is True
    # No daily (chart) price was saved; the market view only shows the lowest offer (#574 D1).
    assert not svc2.history.query(card_id="89631139", source="cardmarket-chart")
    assert [s["source"] for s in svc2.history.query(card_id="89631139")] == ["cardmarket-offer"]
    assert "89631139" in svc2.offers_pricing

    # 3. Verify fetch_and_import_url offloads sync parse/save to a worker thread
    svc3 = PricingService(
        daily_pricing_file=str(tmp_path / "daily3.json"),
        offers_pricing_file=str(tmp_path / "offers3.json"),
    )
    caller_thread_id = threading.get_ident()
    observed_parse_threads: List[int] = []
    orig_parse = svc3.parse_cardmarket_html

    def _spy_parse(text: str):
        observed_parse_threads.append(threading.get_ident())
        return orig_parse(text)

    async def _fake_ok_fetch(url: str) -> PricingFetchResult:
        return PricingFetchResult(ok=True, html=sample_html, status_code=200, url=url)

    svc3.parse_cardmarket_html = _spy_parse  # type: ignore[method-assign]
    svc3.fetch_html_from_url = _fake_ok_fetch  # type: ignore[method-assign]

    out_url = asyncio.run(
        PricingSyncHelper.fetch_and_import_url(
            svc3,
            "https://www.cardmarket.com/en/YuGiOh/Products/Singles/LOB/Blue-Eyes",
            ygo,
            snapshot_date="2026-03-01",
            save_daily=True,
            save_offers=False,
        )
    )
    assert out_url.ok is True
    assert len(observed_parse_threads) == 1
    assert observed_parse_threads[0] != caller_thread_id
    assert "89631139" in svc3.daily_pricing
    assert "89631139" not in svc3.offers_pricing
