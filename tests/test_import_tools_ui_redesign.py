"""
Comprehensive tests for Item #9 (#546): Redesigned Import Tools & DB Pricing Import UI.

Covers:
1. End-to-end ImportSession flows (CSV w/ custom column mapping, Cardmarket, JSON/YAML)
   -> auto-matched vs. ReviewQueueService (source="import") -> zero silent line drops.
2. Non-mutating dry-run preview (ADD / REPLACE / SUBTRACT) + commit via CollectionMerger
   (metadata preserved) + snapshot-based Undo Import rollback.
3. Strict guard against committing unresolved ambiguous_rarity / unmatched items silently.
4. DB Editor PricingSyncHelper handling Cardmarket HTTP 403 / Cloudflare structured error
   + YGOPRODeck & Price Guide JSON fallback cleanly.
5. Lightweight CI purity (zero NiceGUI or heavy ML imports in service layer).
"""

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
from src.services.import_session import ImportSession, inspect_csv
from src.services.importers import StorageConflictPolicy
from src.services.pricing_service import PricingFetchResult, PricingService
from src.services.pricing_sync_helper import (
    PricingSyncHelper,
    SOURCE_CARDMARKET_URL,
    SOURCE_PRICE_GUIDE,
    SOURCE_YGOPRODECK,
    format_price_update_results_html,
)
from src.services.review_queue import (
    REASON_AMBIGUOUS_RARITY,
    ReviewQueueService,
)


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


def test_csv_custom_column_mapping_review_queue_and_zero_silent_drops(tmp_path: Path):
    ygo = _StubYgoService(_sample_cards())
    rq = ReviewQueueService(storage_path=str(tmp_path / "rq.json"))
    session = ImportSession(ygo, review_queue=rq)

    # Custom non-standard headers requiring explicit column mapping
    csv_bytes = (
        "CardTitle;Code;Finish;Copies;Cond;Lang;Ed;Cost;Box\n"
        "Blue-Eyes White Dragon;LOB-EN001;Ultra Rare;2;NM;EN;1st Edition;19.50;Trade Binder\n"
        "Ash Blossom & Joyous Spring;RA01-EN008;;3;NM;EN;Unlimited;4.00;Staples Box\n"
        "Bad Qty Row;LOB-EN005;Ultra Rare;not_a_number;NM;EN;Unlimited;5.00;Trade Binder\n"
        ";;;;NM;EN;Unlimited;;\n"
    ).encode("utf-8")

    # Inspect CSV preview
    preview = inspect_csv(csv_bytes)
    assert preview.delimiter == ";"
    assert preview.total_rows == 4
    assert "CardTitle" in preview.headers

    # Stage with custom mapping
    custom_map = {
        "name": "CardTitle",
        "set_code": "Code",
        "rarity": "Finish",
        "quantity": "Copies",
        "condition": "Cond",
        "language": "Lang",
        "first_edition": "Ed",
        "purchase_price": "Cost",
        "storage_location": "Box",
    }
    summary = session.stage_input(csv_bytes, filename="custom_export.csv", column_map=custom_map)

    assert summary.auto_matched_count == 1
    assert summary.needs_review_count == 1
    # Both invalid quantity row AND missing identifier row must be surfaced — zero silent drops!
    assert summary.unparsed_count == 2
    assert len(session.unparsed_lines) == 2
    reasons = " | ".join(r.reason for r in session.unparsed_lines)
    assert "Invalid quantity" in reasons
    assert "missing card identifier" in reasons.lower()

    # Auto-matched item preserves all metadata
    matched = session.auto_matched[0]
    assert matched.card_id == 89631139
    assert matched.quantity == 2
    assert matched.first_edition is True
    assert matched.purchase_price == 19.5
    assert matched.storage_location == "Trade Binder"

    # Ambiguous rarity row was enqueued into shared ReviewQueueService with source="import"
    pending_import = rq.list_items(status="pending", source="import")
    assert len(pending_import) == 1
    q_item = pending_import[0]
    assert q_item.source == "import"
    assert q_item.reason == REASON_AMBIGUOUS_RARITY
    assert q_item.raw_metadata["purchase_price"] == 4.0
    assert q_item.raw_metadata["storage_location"] == "Staples Box"
    assert len(q_item.candidates) == 3

    # Re-parse with mapping should discard old pending session review items (no duplicates!)
    summary2 = session.reparse_with_mapping(custom_map)
    assert summary2.needs_review_count == 1
    assert len(rq.list_items(status="pending", source="import")) == 1


def test_cardmarket_and_json_yaml_import_zero_silent_drops(tmp_path: Path):
    ygo = _StubYgoService(_sample_cards())
    rq = ReviewQueueService(storage_path=str(tmp_path / "rq.json"))
    session = ImportSession(ygo, review_queue=rq)

    # 1. Cardmarket CSV export
    cm_csv = (
        "Name,Expansion,Set Code,Rarity,Condition,Language,Is First Ed,Count,Price\n"
        "Blue-Eyes White Dragon,LOB,LOB-EN001,Ultra Rare,NM,English,Yes,1,21.00\n"
        "Ash Blossom & Joyous Spring,RA01,RA01-EN008,,NM,English,No,2,3.50\n"
    ).encode("utf-8")
    cm_summary = session.stage_input(cm_csv, filename="cm_order.csv", adapter_name="cardmarket")
    assert cm_summary.auto_matched_count == 1
    assert cm_summary.needs_review_count == 1

    # 2. JSON backup import
    json_payload = json.dumps({
        "name": "Backup",
        "storage_definitions": [{"name": "Vault", "type": "Box"}],
        "cards": [
            {
                "card_id": 46986414,
                "name": "Dark Magician",
                "variants": [
                    {
                        "set_code": "LOB-EN005",
                        "rarity": "Ultra Rare",
                        "image_id": 46986414,
                        "entries": [
                            {
                                "quantity": 2,
                                "condition": "Near Mint",
                                "language": "EN",
                                "first_edition": True,
                                "storage_location": "Vault",
                                "purchase_price": 15.0,
                                "market_value": 18.0,
                                "purchase_date": "2026-01-15",
                            }
                        ],
                    }
                ],
            }
        ],
    }).encode("utf-8")
    json_summary = session.stage_input(json_payload, filename="backup.json", adapter_name="json_backup")
    assert json_summary.auto_matched_count == 1
    assert json_summary.unparsed_count == 0
    assert session.auto_matched[0].purchase_date == "2026-01-15"

    # 3. YAML backup import (valid + invalid YAML never silently dropped)
    yaml_bytes = (
        "name: YAML Backup\n"
        "cards:\n"
        "  - card_id: 89631139\n"
        "    name: Blue-Eyes White Dragon\n"
        "    variants:\n"
        "      - set_code: LOB-EN001\n"
        "        rarity: Ultra Rare\n"
        "        entries:\n"
        "          - quantity: 1\n"
        "            condition: Near Mint\n"
        "            language: EN\n"
    ).encode("utf-8")
    yaml_summary = session.stage_input(yaml_bytes, filename="backup.yaml")
    assert yaml_summary.auto_matched_count == 1
    assert yaml_summary.unparsed_count == 0

    bad_yaml = b":\n  - [unclosed"
    bad_summary = session.stage_input(bad_yaml, filename="broken.yml")
    assert bad_summary.auto_matched_count == 0
    assert bad_summary.unparsed_count == 1
    assert "Invalid YAML" in session.unparsed_lines[0].reason


# ----------------------------------------------------------------------
# 2. Dry-Run Preview, Metadata-Preserving Commit & Undo Import Rollback
# ----------------------------------------------------------------------


def test_dry_run_commit_metadata_preservation_and_undo_rollback(tmp_path: Path):
    ygo = _StubYgoService(_sample_cards())
    rq = ReviewQueueService(storage_path=str(tmp_path / "rq.json"))
    session = ImportSession(ygo, review_queue=rq)

    vid_be = generate_variant_id(89631139, "LOB-EN001", "Ultra Rare", 89631139)
    target = Collection(
        name="Main Collection",
        storage_definitions=[StorageDefinition(name="Main Binder", type="Binder")],
        cards=[
            CollectionCard(
                card_id=89631139,
                name="Blue-Eyes White Dragon",
                variants=[
                    CollectionVariant(
                        variant_id=vid_be,
                        set_code="LOB-EN001",
                        rarity="Ultra Rare",
                        image_id=89631139,
                        entries=[
                            CollectionEntry(
                                condition="Near Mint",
                                language="EN",
                                first_edition=True,
                                quantity=1,
                                storage_location="Main Binder",
                                purchase_price=20.0,
                                market_value=24.0,
                                purchase_date="2025-11-01",
                            )
                        ],
                    )
                ],
            )
        ],
    )

    csv_bytes = (
        "Name,Set Code,Rarity,Quantity,Condition,Language,First Edition,Purchase Price,Market Value,Purchase Date,Storage\n"
        "Blue-Eyes White Dragon,LOB-EN001,Ultra Rare,1,Near Mint,EN,1st Edition,30.00,26.00,2026-02-01,Main Binder\n"
        "Dark Magician,LOB-EN005,Ultra Rare,2,Near Mint,EN,Unlimited,12.50,18.00,2026-02-02,New Box\n"
    ).encode("utf-8")

    session.stage_input(csv_bytes, filename="purchase.csv", target_collection=target)
    assert session.missing_storages == ["New Box"]

    # Dry-run preview in ADD mode MUST NOT mutate target
    preview_add = session.dry_run_preview(target, mode="ADD", storage_policy=StorageConflictPolicy.CREATE_MISSING)
    assert preview_add.can_commit is True
    assert preview_add.before_card_count == 1
    assert preview_add.after_card_count == 4
    assert preview_add.total_quantity_delta == 3
    assert preview_add.created_storages == ["New Box"]
    # Target untouched!
    assert len(target.cards) == 1
    assert target.cards[0].variants[0].entries[0].quantity == 1
    assert len(target.storage_definitions) == 1

    # Dry-run preview in REPLACE mode
    preview_replace = session.dry_run_preview(target, mode="REPLACE", storage_policy=StorageConflictPolicy.CREATE_MISSING)
    assert preview_replace.before_card_count == 1
    assert preview_replace.after_card_count == 3
    assert preview_replace.total_quantity_delta == 2
    assert len(target.cards) == 1  # Still untouched

    # Commit ADD mode via CollectionMerger -> preserves metadata & weighted average purchase_price
    commit_res = session.commit(
        target,
        mode="ADD",
        storage_policy=StorageConflictPolicy.CREATE_MISSING,
        collection_filename="main.json",
    )
    assert commit_res.committed is True
    assert commit_res.committed_items == 2
    assert commit_res.after_card_count == 4
    assert commit_res.can_undo is True

    be_entry = target.cards[0].variants[0].entries[0]
    assert be_entry.quantity == 2
    assert be_entry.purchase_price == 25.0  # Weighted avg of (1*20 + 1*30)/2
    assert be_entry.market_value == 26.0
    assert be_entry.purchase_date == "2025-11-01"
    assert be_entry.storage_location == "Main Binder"
    assert any(s.name == "New Box" for s in target.storage_definitions)

    dm_card = next(c for c in target.cards if c.card_id == 46986414)
    dm_entry = dm_card.variants[0].entries[0]
    assert dm_entry.purchase_price == 12.5
    assert dm_entry.market_value == 18.0
    assert dm_entry.purchase_date == "2026-02-02"
    assert dm_entry.storage_location == "New Box"

    # Undo Import restores exact pre-commit snapshot
    undo_res = session.undo_last_commit(target)
    assert undo_res.undone is True
    assert undo_res.filename == "main.json"
    assert len(target.cards) == 1
    assert target.cards[0].variants[0].entries[0].quantity == 1
    assert target.cards[0].variants[0].entries[0].purchase_price == 20.0
    assert [s.name for s in target.storage_definitions] == ["Main Binder"]
    assert session.can_undo() is False

    # SUBTRACT mode never creates missing storages and subtracts accurately
    sub_csv = (
        "Name,Set Code,Rarity,Quantity,Condition,Language,First Edition,Storage\n"
        "Blue-Eyes White Dragon,LOB-EN001,Ultra Rare,1,Near Mint,EN,1st Edition,Main Binder\n"
    ).encode("utf-8")
    session.stage_input(sub_csv, filename="sold.csv", target_collection=target)
    sub_commit = session.commit(target, mode="SUBTRACT")
    assert sub_commit.committed is True
    assert sub_commit.after_card_count == 0
    assert len(target.cards) == 0


# ----------------------------------------------------------------------
# 3. Strict Guard Against Committing Unresolved Ambiguous Items Silently
# ----------------------------------------------------------------------


def test_strict_guard_blocks_silent_commit_of_unresolved_ambiguous_rarity(tmp_path: Path):
    ygo = _StubYgoService(_sample_cards())
    rq = ReviewQueueService(storage_path=str(tmp_path / "rq.json"))
    session = ImportSession(ygo, review_queue=rq)
    target = Collection(name="Guard Test")

    csv_bytes = (
        "Name,Set Code,Rarity,Quantity,Purchase Price,Storage\n"
        "Blue-Eyes White Dragon,LOB-EN001,Ultra Rare,1,20.00,Binder A\n"
        "Ash Blossom & Joyous Spring,RA01-EN008,,2,4.25,Binder B\n"
    ).encode("utf-8")

    session.stage_input(csv_bytes, filename="mixed.csv", target_collection=target)
    assert len(session.auto_matched) == 1
    assert len(session.get_pending_review_items()) == 1

    # 1. Default commit MUST be blocked while unresolved items exist
    blocked = session.commit(target, mode="ADD", acknowledge_unresolved=False)
    assert blocked.committed is False
    assert blocked.blocked_by_unresolved is True
    assert blocked.unresolved_kept_in_queue == 1
    assert len(target.cards) == 0  # Target not mutated!

    # 2. Explicit acknowledgement commits ONLY resolved items; unresolved stays pending & never guessed
    partial = session.commit(target, mode="ADD", acknowledge_unresolved=True)
    assert partial.committed is True
    assert partial.committed_items == 1
    assert partial.unresolved_kept_in_queue == 1
    assert [c.card_id for c in target.cards] == [89631139]
    assert rq.pending_count(source="import") == 1  # Ash Blossom still safely queued!

    # Undo partial commit, then explicitly resolve Ash Blossom via ReviewQueueService
    session.undo_last_commit(target)
    pending_item = session.get_pending_review_items()[0]
    resolution = rq.resolve_item(pending_item.id, candidate_index=2)  # Secret Rare
    promoted = session.on_review_resolved([resolution])
    assert len(promoted) == 1
    assert promoted[0].rarity == "Secret Rare"
    assert promoted[0].purchase_price == 4.25
    assert promoted[0].storage_location == "Binder B"

    # Now commit succeeds without acknowledgement and includes both cards
    full_commit = session.commit(target, mode="ADD", acknowledge_unresolved=False)
    assert full_commit.committed is True
    assert full_commit.committed_items == 2
    assert full_commit.unresolved_kept_in_queue == 0
    ash_card = next(c for c in target.cards if c.card_id == 14558127)
    assert ash_card.variants[0].rarity == "Secret Rare"
    assert ash_card.variants[0].entries[0].purchase_price == 4.25
    assert ash_card.variants[0].entries[0].storage_location == "Binder B"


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


def test_import_session_and_pricing_helper_lightweight_ci_purity():
    """Service layer modules must import cleanly with nicegui and heavy ML libs blocked."""
    code = """
import sys
blocked = ['nicegui', 'cv2', 'scipy', 'torch', 'ultralytics', 'easyocr', 'doctr', 'langdetect']
for mod in blocked:
    sys.modules[mod] = None

import src.services.import_session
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


def test_r1_01_partial_commit_clears_staged_items_and_prevents_double_commit(tmp_path: Path):
    ygo = _StubYgoService(_sample_cards())
    rq = ReviewQueueService(storage_path=str(tmp_path / "rq.json"))
    session = ImportSession(ygo, review_queue=rq)
    target = Collection(name="R1-01 Collection")

    csv_bytes = (
        "Name,Set Code,Rarity,Quantity,Storage\n"
        "Blue-Eyes White Dragon,LOB-EN001,Ultra Rare,1,Main Binder\n"
        "Ash Blossom & Joyous Spring,RA01-EN008,,2,Staples Box\n"
    ).encode("utf-8")

    session.stage_input(csv_bytes, filename="batch1.csv", target_collection=target)
    pending_item = session.get_pending_review_items()[0]

    # 1. Partial commit commits only Blue-Eyes (qty=1) and clears staged auto_matched
    first_commit = session.commit(target, mode="ADD", acknowledge_unresolved=True)
    assert first_commit.committed is True
    assert first_commit.committed_items == 1
    assert target.cards[0].variants[0].entries[0].quantity == 1

    # 2. Immediate second commit does nothing (no duplication)
    dup_commit = session.commit(target, mode="ADD", acknowledge_unresolved=True)
    assert dup_commit.committed is False
    assert target.cards[0].variants[0].entries[0].quantity == 1

    # 3. Resolve Ash Blossom and commit again -> Blue-Eyes stays qty=1, Ash Blossom added with qty=2
    res = rq.resolve_item(pending_item.id, candidate_index=1)  # Ultra Rare
    session.on_review_resolved([res])
    second_commit = session.commit(target, mode="ADD", acknowledge_unresolved=False)
    assert second_commit.committed is True
    assert second_commit.committed_items == 1

    by_id = {c.card_id: c for c in target.cards}
    assert by_id[89631139].variants[0].entries[0].quantity == 1
    assert by_id[14558127].variants[0].entries[0].quantity == 2


def test_r1_02_staging_second_file_preserves_parked_unresolved_items(tmp_path: Path):
    ygo = _StubYgoService(_sample_cards())
    rq = ReviewQueueService(storage_path=str(tmp_path / "rq.json"))
    session = ImportSession(ygo, review_queue=rq)
    target = Collection(name="R1-02 Collection")

    file1 = (
        "Name,Set Code,Rarity,Quantity\n"
        "Blue-Eyes White Dragon,LOB-EN001,Ultra Rare,1\n"
        "Ash Blossom & Joyous Spring,RA01-EN008,,2\n"
    ).encode("utf-8")
    session.stage_input(file1, filename="file1.csv", target_collection=target)
    parked_id = session.get_pending_review_items()[0].id

    # Partial commit parks Ash Blossom in ReviewQueueService
    res1 = session.commit(target, mode="ADD", acknowledge_unresolved=True)
    assert res1.committed is True
    assert rq.pending_count(source="import") == 1

    # Staging a second file MUST NOT discard File 1's parked item
    file2 = (
        "Name,Set Code,Rarity,Quantity\n"
        "Dark Magician,LOB-EN005,Ultra Rare,1\n"
    ).encode("utf-8")
    session.stage_input(file2, filename="file2.csv", target_collection=target)
    assert rq.pending_count(source="import") == 1
    parked_item = rq.get_item(parked_id)
    assert parked_item is not None
    assert parked_item.status == "pending"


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


def test_r1_05_csv_preset_switch_resets_column_map_and_subtract_reports_skipped(tmp_path: Path):
    ygo = _StubYgoService(_sample_cards())
    rq = ReviewQueueService(storage_path=str(tmp_path / "rq.json"))
    session = ImportSession(ygo, review_queue=rq)

    # 1. Switching CSV preset resets stale custom column_map
    ds_csv = (
        "Folder Name,Quantity,Card Name,Set Code,Card Number,Rarity,Condition,Language,Price Bought\n"
        "Binder 1,2,Blue-Eyes White Dragon,LOB,EN001,Ultra Rare,Near Mint,EN,15.00\n"
    ).encode("utf-8")
    session.stage_input(
        ds_csv,
        filename="ds.csv",
        adapter_name="csv",
        column_map={"name": "Folder Name", "storage_location": "Card Name"},
    )
    assert session.column_map["name"] == "Folder Name"

    session.apply_csv_preset("dragon_shield")
    assert session.csv_preset == "dragon_shield"
    assert session.column_map["name"] == "Card Name"
    assert session.column_map["storage_location"] == "Folder Name"
    assert session.column_map["purchase_price"] == "Price Bought"

    # 2. SUBTRACT on empty collection accurately reports committed_items=0, skipped_items=1
    empty_target = Collection(name="Empty Target")
    sub_csv = (
        "Name,Set Code,Rarity,Quantity\n"
        "Blue-Eyes White Dragon,LOB-EN001,Ultra Rare,1\n"
    ).encode("utf-8")
    session.stage_input(sub_csv, filename="sub.csv", target_collection=empty_target)
    sub_res = session.commit(empty_target, mode="SUBTRACT")
    assert sub_res.committed is False
    assert sub_res.committed_items == 0
    assert sub_res.skipped_items == 1

