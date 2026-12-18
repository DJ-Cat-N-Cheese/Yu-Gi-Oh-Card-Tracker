from __future__ import annotations
import os

import ast
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import MagicMock, patch

import pytest

from src.core.models import (
    ApiCard,
    ApiCardImage,
    ApiCardPrice,
    ApiCardSet,
    Collection,
    StorageDefinition,
)
from src.core.utils import (
    generate_variant_id,
    normalize_card_name,
    normalize_set_code_format_safe,
)
from src.services.cardmarket_parser import CardmarketParser
from src.services.collection_editor import CollectionEditor
from src.services.importers import (
    CardmarketAdapter,
    CollectionMerger,
    CsvColumnMapperAdapter,
    ImportEngine,
    JsonBackupAdapter,
    MergeStorageConflictPolicy,
    PurchasePriceMergePolicy,
    ScanExportAdapter,
    StorageConflictPolicy,
    VariantResolver,
)
from src.services.importers.models import (
    AmbiguousImportItem,
    FailedImportRow,
    ImportRecord,
    ResolvedImportItem,
)
from src.services.pricing_service import PricingFetchResult, PricingService


class FakeYgoService:
    """Pure-Python O(1)-indexed YugiohService double (no NiceGUI dependency)."""

    def __init__(self, cards_by_lang: dict[str, list[ApiCard]]):
        self._cards_cache = cards_by_lang
        self._cards_by_id: dict[str, dict[int, ApiCard]] = {}
        self._cards_by_name: dict[str, dict[str, ApiCard]] = {}
        self._cards_by_normalized_name: dict[str, dict[str, ApiCard]] = {}
        self._cards_by_passcode: dict[str, dict[str, ApiCard]] = {}
        self._variants_by_exact_set_code: dict[str, dict[str, list[tuple[ApiCard, ApiCardSet]]]] = {}
        self._variants_by_format_safe_set_code: dict[str, dict[str, list[tuple[ApiCard, ApiCardSet]]]] = {}
        for lang, cards in cards_by_lang.items():
            self._build_indexes(lang, cards)

    def _build_indexes(self, lang: str, cards: list[ApiCard]) -> None:
        by_id: dict[int, ApiCard] = {}
        by_name: dict[str, ApiCard] = {}
        by_norm: dict[str, ApiCard] = {}
        by_pass: dict[str, ApiCard] = {}
        by_exact: dict[str, list[tuple[ApiCard, ApiCardSet]]] = {}
        by_fmt: dict[str, list[tuple[ApiCard, ApiCardSet]]] = {}

        for card in cards:
            by_id.setdefault(card.id, card)
            by_name.setdefault(card.name.lower(), card)
            norm = normalize_card_name(card.name)
            if norm:
                by_norm.setdefault(norm, card)
            by_pass.setdefault(f"{card.id:08d}", card)
            for cs in card.card_sets:
                if cs.set_code:
                    exact = cs.set_code.strip().upper()
                    by_exact.setdefault(exact, []).append((card, cs))
                    fmt = normalize_set_code_format_safe(exact)
                    if fmt:
                        by_fmt.setdefault(fmt, []).append((card, cs))

        for card in cards:
            for img in card.card_images:
                by_id.setdefault(img.id, card)
                by_pass.setdefault(f"{img.id:08d}", card)
            for cs in card.card_sets:
                if cs.image_id is not None:
                    by_id.setdefault(cs.image_id, card)

        self._cards_by_id[lang] = by_id
        self._cards_by_name[lang] = by_name
        self._cards_by_normalized_name[lang] = by_norm
        self._cards_by_passcode[lang] = by_pass
        self._variants_by_exact_set_code[lang] = by_exact
        self._variants_by_format_safe_set_code[lang] = by_fmt

    def _langs(self, language: str, fallback_languages: bool) -> list[str]:
        langs = [language]
        if fallback_languages:
            for l in self._cards_cache:
                if l not in langs:
                    langs.append(l)
        return langs

    def get_card(self, card_id: int, language: str = "en"):
        return self._cards_by_id.get(language, {}).get(card_id)

    def lookup_card_by_id_or_image(self, card_or_image_id: int, language: str = "en", fallback_languages: bool = True):
        for lang in self._langs(language, fallback_languages):
            card = self._cards_by_id.get(lang, {}).get(card_or_image_id)
            if card is not None:
                return card
        return None

    def lookup_by_exact_set_code(self, set_code: str, language: str = "en", fallback_languages: bool = True):
        key = set_code.strip().upper()
        for lang in self._langs(language, fallback_languages):
            hits = self._variants_by_exact_set_code.get(lang, {}).get(key)
            if hits:
                return list(hits)
        return []

    def lookup_by_format_safe_set_code(self, set_code: str, language: str = "en", fallback_languages: bool = True):
        key = normalize_set_code_format_safe(set_code)
        for lang in self._langs(language, fallback_languages):
            hits = self._variants_by_format_safe_set_code.get(lang, {}).get(key)
            if hits:
                return list(hits)
        return []

    def lookup_by_passcode(self, passcode, language: str = "en", fallback_languages: bool = True):
        raw = str(passcode).strip()
        if not raw.isdigit():
            return None
        key = raw.zfill(8)
        for lang in self._langs(language, fallback_languages):
            card = self._cards_by_passcode.get(lang, {}).get(key)
            if card is not None:
                return card
        return None

    def lookup_by_normalized_name(self, name: str, language: str = "en", fallback_languages: bool = True):
        norm = normalize_card_name(name)
        for lang in self._langs(language, fallback_languages):
            card = self._cards_by_normalized_name.get(lang, {}).get(norm)
            if card is not None:
                return card
        return None


@pytest.fixture
def sample_ygo_service() -> FakeYgoService:
    be_vid_en = generate_variant_id(89631139, "LOB-EN001", "Ultra Rare", 89631139)
    be_vid_legacy = generate_variant_id(89631139, "LOB-E001", "Ultra Rare", 89631139)
    be_vid_neutral = generate_variant_id(89631139, "LOB-001", "Ultra Rare", 89631139)

    blue_eyes = ApiCard(
        id=89631139,
        name="Blue-Eyes White Dragon",
        type="Normal Monster",
        frameType="normal",
        desc="This legendary dragon is a powerful engine of destruction.",
        race="Dragon",
        attribute="LIGHT",
        card_images=[
            ApiCardImage(id=89631139, image_url="https://ex/be1.jpg", image_url_small="https://ex/be1s.jpg"),
            ApiCardImage(id=89631140, image_url="https://ex/be2.jpg", image_url_small="https://ex/be2s.jpg"),
        ],
        card_sets=[
            ApiCardSet(
                variant_id=be_vid_en,
                set_name="Legend of Blue Eyes White Dragon",
                set_code="LOB-EN001",
                set_rarity="Ultra Rare",
                set_price="25.50",
                image_id=89631139,
            ),
            ApiCardSet(
                variant_id=be_vid_legacy,
                set_name="Legend of Blue Eyes White Dragon (EU)",
                set_code="LOB-E001",
                set_rarity="Ultra Rare",
                set_price="45.00",
                image_id=89631139,
            ),
            ApiCardSet(
                variant_id=be_vid_neutral,
                set_name="Legend of Blue Eyes White Dragon (NA)",
                set_code="LOB-001",
                set_rarity="Ultra Rare",
                set_price="99.00",
                image_id=89631139,
            ),
        ],
        card_prices=[ApiCardPrice(cardmarket_price="12.34", tcgplayer_price="15.00")],
    )

    # Dark Magician with two alt arts sharing the SAME set_code and rarity
    dm_vid_art1 = generate_variant_id(46986414, "RA01-EN001", "Quarter Century Secret Rare", 46986414)
    dm_vid_art2 = generate_variant_id(46986414, "RA01-EN001", "Quarter Century Secret Rare", 46986415)
    dm_vid_sdy = generate_variant_id(46986414, "SDY-006", "Ultra Rare", 46986414)

    dark_magician = ApiCard(
        id=46986414,
        name="Dark Magician",
        type="Normal Monster",
        frameType="normal",
        desc="The ultimate wizard in terms of attack and defense.",
        race="Spellcaster",
        attribute="DARK",
        card_images=[
            ApiCardImage(id=46986414, image_url="https://ex/dm1.jpg", image_url_small="https://ex/dm1s.jpg"),
            ApiCardImage(id=46986415, image_url="https://ex/dm2.jpg", image_url_small="https://ex/dm2s.jpg"),
        ],
        card_sets=[
            ApiCardSet(
                variant_id=dm_vid_art1,
                set_name="25th Anniversary Rarity Collection",
                set_code="RA01-EN001",
                set_rarity="Quarter Century Secret Rare",
                set_price="18.00",
                image_id=46986414,
            ),
            ApiCardSet(
                variant_id=dm_vid_art2,
                set_name="25th Anniversary Rarity Collection",
                set_code="RA01-EN001",
                set_rarity="Quarter Century Secret Rare",
                set_price="22.00",
                image_id=46986415,
            ),
            ApiCardSet(
                variant_id=dm_vid_sdy,
                set_name="Starter Deck: Yugi",
                set_code="SDY-006",
                set_rarity="Ultra Rare",
                set_price="0.00",
                image_id=46986414,
            ),
        ],
        card_prices=[ApiCardPrice(cardmarket_price="4.25", tcgplayer_price="5.00")],
    )

    blue_eyes_de = ApiCard(
        id=89631139,
        name="Blauäugiger w. Drache",
        type="Normal Monster",
        frameType="normal",
        desc="Dieser legendäre Drache...",
        race="Dragon",
        attribute="LIGHT",
        card_images=blue_eyes.card_images,
        card_sets=blue_eyes.card_sets,
        card_prices=blue_eyes.card_prices,
    )

    return FakeYgoService({"en": [blue_eyes, dark_magician], "de": [blue_eyes_de]})


# ----------------------------------------------------------------------
# 1. Zero NiceGUI Imports Guarantee
# ----------------------------------------------------------------------

def test_importers_package_has_zero_nicegui_imports():
    importers_dir = Path(__file__).resolve().parents[1] / "src" / "services" / "importers"
    py_files = list(importers_dir.glob("*.py"))
    assert py_files, "Expected importer modules to exist"

    for py_file in py_files:
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("nicegui"), f"NiceGUI import found in {py_file}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith("nicegui"), f"NiceGUI import found in {py_file}"

    # Verify runtime import graph in a clean subprocess
    repo_root = str(Path(__file__).resolve().parents[1])
    code = (
        "import sys; "
        "import src.services.importers; "
        "assert not any(m == 'nicegui' or m.startswith('nicegui.') for m in sys.modules)"
    )
    res = subprocess.run([sys.executable, "-c", code], cwd=repo_root, capture_output=True, text=True)
    assert res.returncode == 0, f"Subprocess failed: {res.stderr}"


# ----------------------------------------------------------------------
# 2. Cardmarket Parser Hardening & Adapter
# ----------------------------------------------------------------------

def test_cardmarket_parser_captures_price_and_zero_silent_drops():
    order_text = """
Order #12345
Yugioh Singles:
2 Blue-Eyes White Dragon (V.1 - Ultra Rare) 001 EN NM LOB UR First Edition Nice card 12,50 EUR
1 Dark Magician 006 DE EX SDY UR 1.234,50 EUR
BROKEN LINE THAT MUST NOT BE SILENTLY DROPPED 99,00 EUR
3 Corrupted Row Missing Price Field
Article Value: 1259,50 EUR
Shipping: 4,00 EUR
Total: 1263,50 EUR
Seller Notes:
This line is outside the singles section and should be ignored.
"""
    rows, failed = CardmarketParser.parse_text_with_failures(order_text)
    assert len(rows) == 2
    assert rows[0].name == "Blue-Eyes White Dragon"
    assert rows[0].purchase_price == 12.5
    assert rows[0].currency == "EUR"
    assert rows[0].first_edition is True
    assert rows[0].comment == "Nice card"

    assert rows[1].name == "Dark Magician"
    assert rows[1].purchase_price == 1234.5
    assert rows[1].first_edition is False

    # Zero silent drops: both malformed candidate lines must appear in failed
    assert len(failed) == 2
    assert any("BROKEN LINE" in f.original_line and f.failure_reason for f in failed)
    assert any("Corrupted Row" in f.original_line and f.failure_reason for f in failed)


def test_cardmarket_adapter_order_wants_and_csv(sample_ygo_service):
    adapter = CardmarketAdapter()

    # Order text
    order_bytes = (
        "Yugioh Singles:\n"
        "2 Blue-Eyes White Dragon 001 EN NM LOB UR First Edition 9,95 EUR\n"
        "Malformed Line Inside Singles\n"
    ).encode("utf-8")
    order_res = adapter.parse(order_bytes, filename="order.txt")
    assert len(order_res.records) == 1
    assert order_res.records[0].purchase_price == 9.95
    assert len(order_res.failed_rows) == 1
    assert order_res.failed_rows[0].reason
    assert "Malformed Line" in order_res.failed_rows[0].source_line

    # Wants list
    wants_bytes = b"3x Blue-Eyes White Dragon (LOB-EN001) [NM]\nnot-a-valid-wants-line\n"
    wants_res = adapter.parse(wants_bytes, filename="wants.txt")
    assert len(wants_res.records) == 1
    assert wants_res.records[0].quantity == 3
    assert wants_res.records[0].set_code == "LOB-EN001"
    assert len(wants_res.failed_rows) == 1

    # Cardmarket CSV export
    cm_csv = (
        "Article,Set Code,Rarity,Condition,Language,Is First Ed,Count,Price\n"
        "Blue-Eyes White Dragon,LOB-EN001,Ultra Rare,NM,English,true,2,\"14,25 EUR\"\n"
    ).encode("utf-8")
    csv_res = adapter.parse(cm_csv, filename="cm_export.csv")
    assert len(csv_res.records) == 1
    assert csv_res.records[0].purchase_price == 14.25
    assert csv_res.records[0].first_edition is True


# ----------------------------------------------------------------------
# 3. VariantResolver: Format-Safe Set Codes & Alt-Art Disambiguation
# ----------------------------------------------------------------------

def test_variant_resolver_format_safe_set_codes_no_collisions(sample_ygo_service):
    resolver = VariantResolver(sample_ygo_service)

    # 2-letter DE resolves format-safe to 2-letter LOB-EN001, NOT LOB-E001 or LOB-001
    res_2 = resolver.resolve_record(ImportRecord(set_code="LOB-DE001", rarity="Ultra Rare", quantity=1))
    assert isinstance(res_2, ResolvedImportItem)
    assert res_2.set_code == "LOB-EN001"

    # 1-letter legacy G resolves format-safe to 1-letter LOB-E001, NOT LOB-EN001 or LOB-001
    res_1 = resolver.resolve_record(ImportRecord(set_code="LOB-G001", rarity="Ultra Rare", quantity=1))
    assert isinstance(res_1, ResolvedImportItem)
    assert res_1.set_code == "LOB-E001"

    # 0-letter neutral resolves to LOB-001, NOT LOB-EN001 or LOB-E001
    res_0 = resolver.resolve_record(ImportRecord(set_code="LOB-001", rarity="Ultra Rare", quantity=1))
    assert isinstance(res_0, ResolvedImportItem)
    assert res_0.set_code == "LOB-001"


def test_variant_resolver_alt_art_ambiguity_and_image_id_disambiguation(sample_ygo_service):
    resolver = VariantResolver(sample_ygo_service)

    # Two alt arts share RA01-EN001 Quarter Century Secret Rare -> must emit AmbiguousImportItem
    amb = resolver.resolve_record(
        ImportRecord(set_code="RA01-EN001", rarity="Quarter Century Secret Rare", quantity=1, source_line="row1")
    )
    assert isinstance(amb, AmbiguousImportItem)
    assert len(amb.candidates) == 2
    assert {c.image_id for c in amb.candidates} == {46986414, 46986415}

    # Providing image_id disambiguates cleanly and preserves image_id
    resolved = resolver.resolve_record(
        ImportRecord(
            set_code="RA01-EN001",
            rarity="Quarter Century Secret Rare",
            image_id=46986415,
            quantity=1,
            source_line="row2",
        )
    )
    assert isinstance(resolved, ResolvedImportItem)
    assert resolved.image_id == 46986415
    assert resolved.card_id == 46986414


def test_variant_resolver_passcode_and_multilingual_name(sample_ygo_service):
    resolver = VariantResolver(sample_ygo_service)

    # Passcode lookup
    res_pass = resolver.resolve_record(
        ImportRecord(passcode="46986414", set_code="SDY-006", rarity="Ultra Rare", quantity=2)
    )
    assert isinstance(res_pass, ResolvedImportItem)
    assert res_pass.card_id == 46986414
    assert res_pass.set_code == "SDY-006"

    # Normalized multilingual German name lookup
    res_de = resolver.resolve_record(
        ImportRecord(name="Blauäugiger w. Drache", set_code="LOB-EN001", rarity="Ultra Rare", quantity=1)
    )
    assert isinstance(res_de, ResolvedImportItem)
    assert res_de.card_id == 89631139


# ----------------------------------------------------------------------
# 4. JSON/YAML Backup & Scan Export + Storage Conflict Policies
# ----------------------------------------------------------------------

def test_json_and_yaml_backup_preserves_all_metadata_and_storage_defs(sample_ygo_service):
    payload = {
        "name": "My Backup",
        "storage_definitions": [
            {"name": "Trade Binder", "type": "Binder", "description": "High value"}
        ],
        "cards": [
            {
                "card_id": 46986414,
                "name": "Dark Magician",
                "variants": [
                    {
                        "set_code": "RA01-EN001",
                        "rarity": "Quarter Century Secret Rare",
                        "image_id": 46986415,
                        "entries": [
                            {
                                "quantity": 2,
                                "condition": "Mint",
                                "language": "DE",
                                "first_edition": True,
                                "storage_location": "Trade Binder",
                                "purchase_price": 19.50,
                                "market_value": 24.00,
                                "purchase_date": "2026-05-01",
                            }
                        ],
                    }
                ],
            }
        ],
    }

    engine = ImportEngine(sample_ygo_service)

    # JSON roundtrip
    target_json = Collection(name="Target JSON")
    batch = engine.stage(json.dumps(payload).encode("utf-8"), filename="backup.json", target_collection=target_json)
    assert len(batch.resolved) == 1
    assert batch.missing_storages == ["Trade Binder"]
    engine.apply(batch, target_json, storage_policy=StorageConflictPolicy.CREATE_MISSING)

    assert len(target_json.storage_definitions) == 1
    assert target_json.storage_definitions[0].type == "Binder"
    assert target_json.storage_definitions[0].description == "High value"
    entry = target_json.cards[0].variants[0].entries[0]
    assert entry.storage_location == "Trade Binder"
    assert entry.purchase_price == 19.50
    assert entry.market_value == 24.00
    assert entry.purchase_date == "2026-05-01"
    assert target_json.cards[0].variants[0].image_id == 46986415

    # YAML roundtrip (when PyYAML installed)
    yaml = pytest.importorskip("yaml")
    yaml_bytes = yaml.safe_dump(payload).encode("utf-8")
    target_yaml = Collection(name="Target YAML")
    y_batch = engine.stage(yaml_bytes, filename="backup.yaml", target_collection=target_yaml)
    assert len(y_batch.resolved) == 1
    engine.apply(y_batch, target_yaml, storage_policy=StorageConflictPolicy.CREATE_MISSING)
    assert target_yaml.cards[0].variants[0].entries[0].purchase_price == 19.50


def test_scan_export_legacy_and_nested_storage_policies(sample_ygo_service):
    legacy_scan = [
        {
            "card_id": 89631139,
            "set_code": "LOB-EN001",
            "rarity": "Ultra Rare",
            "image_id": 89631139,
            "quantity": 1,
            "condition": "Near Mint",
            "language": "EN",
            "first_edition": True,
            "storage_location": "Scanner Box",
            "purchase_price": 15.0,
        }
    ]
    raw = json.dumps(legacy_scan).encode("utf-8")
    engine = ImportEngine(sample_ygo_service)

    # ABORT policy leaves collection untouched
    col_abort = Collection(name="Col Abort")
    b_abort = engine.stage(raw, filename="scan.json", target_collection=col_abort)
    assert b_abort.missing_storages == ["Scanner Box"]
    engine.apply(b_abort, col_abort, storage_policy=StorageConflictPolicy.ABORT)
    assert b_abort.aborted is True
    assert col_abort.total_cards == 0

    # CREATE_MISSING policy creates storage definition and applies
    col_create = Collection(name="Col Create")
    b_create = engine.stage(raw, filename="scan.json", target_collection=col_create)
    engine.apply(b_create, col_create, storage_policy=StorageConflictPolicy.CREATE_MISSING)
    assert b_create.created_storages == ["Scanner Box"]
    assert col_create.cards[0].variants[0].entries[0].storage_location == "Scanner Box"
    assert col_create.cards[0].variants[0].entries[0].purchase_price == 15.0

    # REMAP policy remaps to existing storage
    col_remap = Collection(name="Col Remap", storage_definitions=[StorageDefinition(name="Main Binder")])
    b_remap = engine.stage(raw, filename="scan.json", target_collection=col_remap)
    engine.apply(
        b_remap,
        col_remap,
        storage_policy=StorageConflictPolicy.REMAP,
        storage_remap={"Scanner Box": "Main Binder"},
    )
    assert col_remap.cards[0].variants[0].entries[0].storage_location == "Main Binder"

    # UNASSIGNED policy clears storage_location to None
    col_unassigned = Collection(name="Col Unassigned")
    b_unassigned = engine.stage(raw, filename="scan.json", target_collection=col_unassigned)
    engine.apply(b_unassigned, col_unassigned, storage_policy=StorageConflictPolicy.UNASSIGNED)
    assert col_unassigned.cards[0].variants[0].entries[0].storage_location is None


# ----------------------------------------------------------------------
# 5. CSV Column Mapper + Presets (TCGPlayer, Neuron, Cardcluster, Dragon Shield, Custom)
# ----------------------------------------------------------------------

def test_csv_column_mapper_presets_and_custom_mapping(sample_ygo_service):
    adapter = CsvColumnMapperAdapter()
    engine = ImportEngine(sample_ygo_service)

    # TCGPlayer preset
    tcg_csv = (
        "Add to Quantity,Product Name,Set Code,Rarity,Condition,Printing,Language,Purchase Price\n"
        "2,Blue-Eyes White Dragon,LOB-EN001,Ultra Rare,Near Mint,1st Edition,English,$24.99\n"
    ).encode("utf-8")
    tcg_batch = engine.stage(tcg_csv, filename="tcgplayer.csv")
    assert tcg_batch.source_format == "csv:tcgplayer"
    assert len(tcg_batch.resolved) == 1
    assert tcg_batch.resolved[0].first_edition is True
    assert tcg_batch.resolved[0].purchase_price == 24.99

    # Yu-Gi-Oh! Neuron preset
    neuron_csv = (
        "Card Name,Passcode,Set Code,Rarity,Quantity,Language\n"
        "Dark Magician,46986414,SDY-006,Ultra Rare,3,EN\n"
    ).encode("utf-8")
    neuron_batch = engine.stage(neuron_csv, filename="neuron.csv")
    assert neuron_batch.source_format == "csv:neuron"
    assert len(neuron_batch.resolved) == 1
    assert neuron_batch.resolved[0].quantity == 3
    assert neuron_batch.resolved[0].card_id == 46986414

    # Cardcluster preset (German headers + semicolon delimiter)
    cc_csv = (
        "Karte;set_code;Seltenheit;Anzahl;Zustand;Sprache;first_edition;Ordner;Preis\n"
        "Blue-Eyes White Dragon;LOB-EN001;Ultra Rare;1;NM;DE;true;Ordner A;18,50\n"
    ).encode("utf-8")
    cc_batch = engine.stage(cc_csv, filename="cardcluster.csv")
    assert cc_batch.source_format == "csv:cardcluster"
    assert len(cc_batch.resolved) == 1
    assert cc_batch.resolved[0].storage_location == "Ordner A"
    assert cc_batch.resolved[0].purchase_price == 18.5

    # Dragon Shield preset
    ds_csv = (
        "Folder Name,Quantity,Card Name,Set Code,Card Number,Rarity,Condition,Printing,Language,Price Bought,Date Bought\n"
        "Dragon Binder,1,Blue-Eyes White Dragon,LOB,EN001,Ultra Rare,Near Mint,1st Edition,English,30.00,2026-04-12\n"
    ).encode("utf-8")
    ds_batch = engine.stage(ds_csv, filename="dragon_shield.csv")
    assert ds_batch.source_format == "csv:dragon_shield"
    assert len(ds_batch.resolved) == 1
    assert ds_batch.resolved[0].storage_location == "Dragon Binder"
    assert ds_batch.resolved[0].purchase_date == "2026-04-12"

    # Custom TSV with explicit column_map + invalid row reporting
    custom_tsv = (
        "MyCard\tMyCode\tMyRar\tMyQty\tMyBox\tMyCost\n"
        "Blue-Eyes White Dragon\tLOB-EN001\tUR\t2\tVault\t11.25\n"
        "Blue-Eyes White Dragon\tLOB-EN001\tUR\tNOT_A_NUM\tVault\t11.25\n"
    ).encode("utf-8")
    custom_res = adapter.parse(
        custom_tsv,
        filename="custom.tsv",
        column_map={
            "name": "MyCard",
            "set_code": "MyCode",
            "rarity": "MyRar",
            "quantity": "MyQty",
            "storage_location": "MyBox",
            "purchase_price": "MyCost",
        },
    )
    assert len(custom_res.records) == 1
    assert custom_res.records[0].storage_location == "Vault"
    assert custom_res.records[0].purchase_price == 11.25
    assert len(custom_res.failed_rows) == 1
    assert "Invalid quantity" in custom_res.failed_rows[0].reason


# ----------------------------------------------------------------------
# 6. Metadata-Preserving CollectionMerger
# ----------------------------------------------------------------------

def test_collection_merger_preserves_metadata_and_storage_policies(sample_ygo_service):
    be = sample_ygo_service.get_card(89631139)

    col_a = Collection(
        name="Col A",
        storage_definitions=[StorageDefinition(name="Binder 1", type="Binder", description="From A")],
    )
    CollectionEditor.apply_change(
        col_a, be, "LOB-EN001", "Ultra Rare", "EN", 2, "Near Mint", True,
        image_id=89631139, mode="ADD", storage_location="Binder 1",
        purchase_price=10.0, market_value=20.0, purchase_date="2026-01-10",
    )

    col_b = Collection(
        name="Col B",
        storage_definitions=[
            StorageDefinition(name="Binder 1", type="Box", description="From B"),
            StorageDefinition(name="Deck Box", type="Box", description="Only in B"),
        ],
    )
    CollectionEditor.apply_change(
        col_b, be, "LOB-EN001", "Ultra Rare", "EN", 2, "Near Mint", True,
        image_id=89631139, mode="ADD", storage_location="Binder 1",
        purchase_price=20.0, market_value=25.0, purchase_date="2026-02-15",
    )

    # KEEP_A + WEIGHTED_AVERAGE
    merged_wa = CollectionMerger.merge(
        col_a,
        col_b,
        storage_conflict_policy=MergeStorageConflictPolicy.KEEP_A,
        purchase_price_policy=PurchasePriceMergePolicy.WEIGHTED_AVERAGE,
    )
    assert {s.name for s in merged_wa.storage_definitions} == {"Binder 1", "Deck Box"}
    b1 = next(s for s in merged_wa.storage_definitions if s.name == "Binder 1")
    assert b1.description == "From A"
    entry = merged_wa.cards[0].variants[0].entries[0]
    assert entry.quantity == 4
    assert entry.purchase_price == 15.0  # (2*10 + 2*20) / 4
    assert entry.market_value == 25.0
    assert entry.purchase_date == "2026-01-10"

    # KEEP_B + KEEP_EXISTING
    merged_ke = CollectionMerger.merge(
        col_a,
        col_b,
        storage_conflict_policy=MergeStorageConflictPolicy.KEEP_B,
        purchase_price_policy=PurchasePriceMergePolicy.KEEP_EXISTING,
    )
    b1_b = next(s for s in merged_ke.storage_definitions if s.name == "Binder 1")
    assert b1_b.description == "From B"
    assert merged_ke.cards[0].variants[0].entries[0].purchase_price == 10.0

    # RENAME_B keeps both storages and remaps B's entries cleanly
    merged_rename = CollectionMerger.merge(
        col_a,
        col_b,
        storage_conflict_policy=MergeStorageConflictPolicy.RENAME_B,
    )
    storage_names = {s.name for s in merged_rename.storage_definitions}
    assert "Binder 1" in storage_names
    assert "Binder 1 (Col B)" in storage_names
    assert "Deck Box" in storage_names
    entries = merged_rename.cards[0].variants[0].entries
    assert len(entries) == 2
    assert {e.storage_location for e in entries} == {"Binder 1", "Binder 1 (Col B)"}

    # Originals remain unmutated
    assert col_a.total_cards == 2
    assert col_b.total_cards == 2


# ----------------------------------------------------------------------
# 7. PricingService Shared Resolver + #536 Fix (403, Price Guide JSON, YGOPRODeck Fallback)
# ----------------------------------------------------------------------

def test_pricing_service_uses_shared_variant_resolver(tmp_path, sample_ygo_service):
    svc = PricingService(
        daily_pricing_file=str(tmp_path / "daily.json"),
        offers_pricing_file=str(tmp_path / "offers.json"),
    )
    parsed_info = {
        "card_info": {
            "title": "Blue-Eyes White Dragon (V.1 - Ultra Rare) - YGO Singles",
            "number": "001",
            "printed_in": "Legend of Blue Eyes White Dragon",
            "rarity": "Ultra Rare",
            "url": "https://www.cardmarket.com/en/YuGiOh/Products/Singles/Legend-of-Blue-Eyes-White-Dragon/Blue-Eyes",
        }
    }
    card_id, variant_id, candidates = svc.resolve_card_variant(parsed_info, sample_ygo_service)
    assert card_id == "89631139"
    assert variant_id == generate_variant_id(89631139, "LOB-EN001", "Ultra Rare", 89631139)
    assert len(candidates) == 1


@pytest.mark.asyncio
async def test_pricing_service_fetch_html_403_and_cloudflare_structured_result(tmp_path):
    svc = PricingService(
        daily_pricing_file=str(tmp_path / "daily.json"),
        offers_pricing_file=str(tmp_path / "offers.json"),
    )

    class _FakeResponse:
        def __init__(self, status, body, headers=None):
            self.status = status
            self._body = body
            self.headers = headers or {}

        async def text(self):
            return self._body

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

    class _FakeSession:
        def __init__(self, resp):
            self._resp = resp

        def get(self, url, headers=None):
            return self._resp

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

    # Case 1: HTTP 403 Cloudflare challenge
    cf_resp = _FakeResponse(403, "<html><title>Just a moment...</title></html>", {"cf-mitigated": "challenge"})
    with patch("src.services.pricing_service.aiohttp") as mock_aiohttp:
        mock_aiohttp.ClientSession.return_value = _FakeSession(cf_resp)
        res = await svc.fetch_html_from_url("https://www.cardmarket.com/en/YuGiOh/Products/Singles/LOB/Blue-Eyes")
        assert isinstance(res, PricingFetchResult)
        assert res.ok is False
        assert bool(res) is False
        assert res.status_code == 403
        assert res.error_code == "CLOUDFLARE_CHALLENGE"
        assert "Price Guide JSON" in res.message

    # Case 2: Plain HTTP 403
    resp_403 = _FakeResponse(403, "Forbidden")
    with patch("src.services.pricing_service.aiohttp") as mock_aiohttp:
        mock_aiohttp.ClientSession.return_value = _FakeSession(resp_403)
        res = await svc.fetch_html_from_url("https://www.cardmarket.com/test")
        assert res.ok is False
        assert res.status_code == 403
        assert res.error_code == "HTTP_403_BLOCKED"

    # Case 3: HTTP 200 OK
    resp_200 = _FakeResponse(200, "<html><title>Blue-Eyes</title></html>")
    with patch("src.services.pricing_service.aiohttp") as mock_aiohttp:
        mock_aiohttp.ClientSession.return_value = _FakeSession(resp_200)
        res = await svc.fetch_html_from_url("https://www.cardmarket.com/test")
        assert res.ok is True
        assert bool(res) is True
        assert res.status_code == 200
        assert "<title>Blue-Eyes</title>" in res.html


def test_pricing_service_cardmarket_price_guide_json_and_ygoprodeck_fallback(tmp_path, sample_ygo_service):
    daily_file = tmp_path / "daily_card_pricing.json"
    offers_file = tmp_path / "cardmarket_offers_pricing.json"
    svc = PricingService(daily_pricing_file=str(daily_file), offers_pricing_file=str(offers_file))

    # Official Cardmarket price_guide_6.json + products_singles_6.json catalog
    price_guide = {
        "version": 1,
        "createdAt": "2026-12-16T00:00:00+0100",
        "priceGuides": [
            {"idProduct": 5001, "avg": 29.0, "low": 20.0, "trend": 27.45},
            {"idProduct": 9999, "avg": 1.0, "low": 0.5, "trend": 0.75},
        ],
    }
    products_catalog = {
        "products": [
            {
                "idProduct": 5001,
                "name": "Blue-Eyes White Dragon (V.1 - Ultra Rare)",
                "set_code": "LOB-EN001",
                "rarity": "Ultra Rare",
            }
        ]
    }
    summary = svc.import_cardmarket_price_guide(
        price_guide,
        ygo_service=sample_ygo_service,
        products_catalog=products_catalog,
    )
    assert summary["matched"] == 1
    assert summary["unmatched"] == 1
    assert summary["snapshot_date"] == "2026-12-16"

    be_vid = generate_variant_id(89631139, "LOB-EN001", "Ultra Rare", 89631139)
    assert svc.daily_pricing["89631139"][be_vid]["cardmarket"]["2026-12-16"] == 27.45
    # Price history is the store of record; the legacy file is never written again.
    assert (tmp_path / "price_history.json").exists()
    assert not daily_file.exists()

    # YGOPRODeck refresh records set prices per printing (USD) and card-level prices with
    # their real source (#574: they used to be stored as "cardmarket" variant prices).
    ygo_summary = svc.refresh_prices_from_ygoprodeck(
        sample_ygo_service,
        language="en",
        snapshot_date="2026-12-17",
    )
    assert ygo_summary["updated_variants"] == 6
    sdy_vid = generate_variant_id(46986414, "SDY-006", "Ultra Rare", 46986414)
    # SDY-006 had set_price="0.00": no printing price, only the card-level Cardmarket price ("4.25"),
    # which (D1) is also recorded per printing so the existing screens show it.
    assert [s["source"] for s in svc.history.query(variant_id=sdy_vid, since="2026-12-17")] == ["ygoprodeck-cardmarket"]
    assert svc.daily_pricing["46986414"][sdy_vid]["cardmarket"]["2026-12-17"] == 4.25
    assert svc.describe_market_source(svc.market_price_info("46986414", sdy_vid)) == "YGOPRODeck (Cardmarket price), 2026-12-17"
    card_level = svc.history.latest(card_id="46986414", kind="card", source="ygoprodeck-cardmarket")
    assert card_level[0]["currency"] == "EUR" and card_level[0]["point"]["p"] == 4.25
    set_price = svc.history.latest(variant_id=be_vid, source="ygoprodeck-setprice")
    assert set_price[0]["currency"] == "USD" and set_price[0]["point"]["p"] == 25.5
    # USD set prices no longer show up as Euro Cardmarket prices in the UI view.
    assert svc.daily_pricing["89631139"][be_vid]["cardmarket"].get("2026-12-17") != 25.5


# ----------------------------------------------------------------------
# 8. Round 2 Review Regression Tests (R1-01 through R1-05)
# ----------------------------------------------------------------------

def test_r1_01_unlisted_alt_art_image_id_distinct_variant_no_collision(sample_ygo_service):
    be = sample_ygo_service.get_card(89631139)
    col = Collection(name="Alt-Art Collection")
    # Existing default-art printing (image_id=89631139)
    CollectionEditor.apply_change(
        col, be, "LOB-EN001", "Ultra Rare", "EN", 1, "Near Mint", True,
        image_id=89631139, mode="ADD",
    )

    # Backup carries unlisted alt-art image_id=89631140 without explicit variant_id
    backup_payload = {
        "name": "Alt Art Backup",
        "cards": [
            {
                "card_id": 89631139,
                "name": "Blue-Eyes White Dragon",
                "variants": [
                    {
                        "set_code": "LOB-EN001",
                        "rarity": "Ultra Rare",
                        "image_id": 89631140,
                        "entries": [
                            {"quantity": 1, "condition": "Near Mint", "language": "EN", "first_edition": True}
                        ],
                    }
                ],
            }
        ],
    }
    engine = ImportEngine(sample_ygo_service)
    batch = engine.stage(json.dumps(backup_payload).encode("utf-8"), filename="alt_backup.json", target_collection=col)
    assert len(batch.resolved) == 1
    assert batch.resolved[0].image_id == 89631140
    assert batch.resolved[0].variant_id == generate_variant_id(89631139, "LOB-EN001", "Ultra Rare", 89631140)

    engine.apply(batch, col, mode="ADD")
    assert len(col.cards) == 1
    variants = col.cards[0].variants
    assert len(variants) == 2
    assert {v.image_id for v in variants} == {89631139, 89631140}
    assert len({v.variant_id for v in variants}) == 2
    assert all(v.total_quantity == 1 for v in variants)


def test_r1_02_cardmarket_parser_total_defense_shogun_mint_and_multi_currency():
    order_text = """
Yugioh Singles:
1 Total Defense Shogun 012 EN NM CT1 SCR 1,50 EUR
2 Blue-Eyes White Dragon 001 EN M LOB UR 19.99 USD
1 Dark Magician 006 EN EX SDY UR 15.50 GBP
Total: 36,99 EUR
"""
    rows, failed = CardmarketParser.parse_text_with_failures(order_text)
    assert len(failed) == 0
    assert len(rows) == 3

    assert rows[0].name == "Total Defense Shogun"
    assert rows[0].purchase_price == 1.5
    assert rows[0].currency == "EUR"

    assert rows[1].name == "Blue-Eyes White Dragon"
    assert rows[1].condition == "M"
    assert rows[1].set_condition == "Mint"
    assert rows[1].purchase_price == 19.99
    assert rows[1].currency == "USD"

    assert rows[2].name == "Dark Magician"
    assert rows[2].purchase_price == 15.5
    assert rows[2].currency == "GBP"


def test_r1_03_pricing_service_malformed_json_and_sync_save_pricing_data(tmp_path, sample_ygo_service):
    svc = PricingService(
        daily_pricing_file=str(tmp_path / "daily.json"),
        offers_pricing_file=str(tmp_path / "offers.json"),
    )

    # Malformed JSON price guide returns structured error without raising
    res_bad_json = svc.import_cardmarket_price_guide("{malformed", ygo_service=sample_ygo_service)
    assert res_bad_json["matched"] == 0
    assert res_bad_json["errors"]

    # Malformed products catalog returns structured error without raising
    res_bad_cat = svc.import_cardmarket_price_guide(
        {"priceGuides": []},
        ygo_service=sample_ygo_service,
        products_catalog="{bad_catalog",
    )
    assert res_bad_cat["matched"] == 0
    assert res_bad_cat["errors"]

    # Synchronous save_pricing_data with ygo_service + URL outside any running event loop does not crash
    be_vid = generate_variant_id(89631139, "LOB-EN001", "Ultra Rare", 89631139)
    svc.save_pricing_data(
        card_id="89631139",
        variant_id=be_vid,
        html_date="2026-12-17",
        parsed_data={
            "prices": [("17.12.2026", 31.25)],
            "offers": [],
            "card_info": {"url": "https://www.cardmarket.com/en/YuGiOh/Products/Singles/LOB/Blue-Eyes"},
        },
        save_daily=True,
        save_offers=False,
        ygo_service=sample_ygo_service,
    )
    assert svc.daily_pricing["89631139"][be_vid]["cardmarket"]["2026-12-17"] == 31.25


def test_r1_04_pricing_service_atomic_save_json_no_tmp_leftovers(tmp_path, sample_ygo_service):
    daily_file = tmp_path / "daily.json"
    offers_file = tmp_path / "offers.json"
    svc = PricingService(daily_pricing_file=str(daily_file), offers_pricing_file=str(offers_file))

    svc.refresh_prices_from_ygoprodeck(sample_ygo_service, snapshot_date="2026-12-17")
    assert svc.history.path and os.path.exists(svc.history.path)
    assert not list(tmp_path.glob("*.tmp"))

    svc._save_json(str(daily_file), {"ok": True})
    original_content = daily_file.read_text(encoding="utf-8")

    # Simulate mid-write os.replace failure: target remains intact and temp file is cleaned up
    with patch("src.services.pricing_service.os.replace", side_effect=OSError("simulated replace failure")):
        svc._save_json(str(daily_file), {"corrupted": True})

    assert daily_file.read_text(encoding="utf-8") == original_content
    assert not list(tmp_path.glob("*.tmp"))


def test_r1_05_subtract_mode_does_not_create_missing_storages(sample_ygo_service):
    scan_payload = [
        {
            "card_id": 89631139,
            "set_code": "LOB-EN001",
            "rarity": "Ultra Rare",
            "image_id": 89631139,
            "quantity": 1,
            "condition": "Near Mint",
            "language": "EN",
            "first_edition": True,
            "storage_location": "Ghost Box",
        }
    ]
    col = Collection(name="Empty Target")
    engine = ImportEngine(sample_ygo_service)
    batch = engine.stage(json.dumps(scan_payload).encode("utf-8"), filename="scan.json", target_collection=col)

    engine.apply(batch, col, mode="SUBTRACT", storage_policy=StorageConflictPolicy.CREATE_MISSING)
    assert batch.aborted is False
    assert batch.created_storages == []
    assert col.storage_definitions == []
    assert col.total_cards == 0
