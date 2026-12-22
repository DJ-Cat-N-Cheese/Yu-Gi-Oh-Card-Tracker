"""Price history store (#574): lossless legacy migration, validation, queries."""

import json

import pytest

from src.core.audit import audit
from src.services.price_history import PriceHistoryStore, PriceValidationError, normalize_point
from src.services.pricing_service import PricingService

# Fictional data in the exact shape PricingService wrote before #574.
LEGACY_DAILY = {
    "89631139": {
        "v-lob": {"cardmarket": {"2025-08-27": 21.5, "2025-08-28": 22, "2026-05-09": 19.99}},
        "v-sdk": {"cardmarket": {"2026-01-03": 3.1}},
    },
    "46986414": {"v-sdy": {"cardmarket": {"2025-09-01": 0.02}, "tcgplayer": {"2025-09-01": 0.05}}},
}
LEGACY_OFFERS = {
    "89631139": {
        "v-lob": {
            "cardmarket": {
                "2021-02-18": {"offers": [
                    {"seller_name": "Fictional Seller", "seller_location": "Germany", "condition": "NM",
                     "first_edition": True, "quantity": 2, "comment": "", "price": 30.0},
                    {"seller_name": "Other Seller", "seller_location": "France", "condition": "EX",
                     "first_edition": False, "quantity": 1, "comment": "small crease", "price": 24.5},
                ]},
                "2026-05-10": {"offers": []},
            }
        }
    }
}


# D1: the market view is the legacy daily data plus, on days without another value, the
# lowest Cardmarket offer of that day (2021-02-18: 24.5).
DAILY_VIEW = json.loads(json.dumps(LEGACY_DAILY))
DAILY_VIEW["89631139"]["v-lob"]["cardmarket"]["2021-02-18"] = 24.5


@pytest.fixture(autouse=True)
def isolated_audit(tmp_path):
    audit.set_directory(str(tmp_path / "audit"))
    yield tmp_path / "audit"
    audit.set_directory(None)


@pytest.fixture
def legacy_dir(tmp_path):
    prices = tmp_path / "prices"
    prices.mkdir()
    (prices / "daily_card_pricing.json").write_text(json.dumps(LEGACY_DAILY))
    (prices / "cardmarket_offers_pricing.json").write_text(json.dumps(LEGACY_OFFERS))
    return prices


def test_legacy_files_migrate_losslessly_and_round_trip(legacy_dir):
    svc = PricingService(str(legacy_dir / "daily_card_pricing.json"), str(legacy_dir / "cardmarket_offers_pricing.json"))
    assert svc.daily_pricing == DAILY_VIEW
    assert svc.offers_pricing == LEGACY_OFFERS

    store_file = legacy_dir / "price_history.json"
    doc = json.loads(store_file.read_text())
    assert doc["schema_version"] == 1
    assert {k: doc["migrated_from"]["daily_card_pricing.json"][k] for k in ("points", "added")} == {"points": 6, "added": 6}
    assert doc["migrated_from"]["cardmarket_offers_pricing.json"]["offers"] == 2
    assert len(doc["migrated_from"]["daily_card_pricing.json"]["sha256"]) == 64
    # Legacy files are left untouched as a backup.
    assert json.loads((legacy_dir / "daily_card_pricing.json").read_text()) == LEGACY_DAILY

    # A fresh process reads the store (not the legacy files) and sees the same data.
    (legacy_dir / "daily_card_pricing.json").unlink()
    again = PricingService(str(legacy_dir / "daily_card_pricing.json"), str(legacy_dir / "cardmarket_offers_pricing.json"))
    assert again.daily_pricing == DAILY_VIEW
    assert again.offers_pricing == LEGACY_OFFERS

    # Provenance: migrated values are labelled as legacy, offers keep every field.
    series = again.history.query(variant_id="v-lob", price_type="offer")
    assert series[0]["source"] == "cardmarket-offer"
    assert series[0]["points"][1]["x"]["offer"]["comment"] == "small crease"
    legacy = again.history.latest(card_id="89631139", variant_id="v-lob", source="legacy-daily")
    assert legacy[0]["point"] == {"t": "2026-05-09", "p": 19.99} and legacy[0]["currency"] == "EUR"


def test_new_points_show_in_ui_view_and_offers_replace_per_day(legacy_dir):
    svc = PricingService(str(legacy_dir / "daily_card_pricing.json"), str(legacy_dir / "cardmarket_offers_pricing.json"))
    svc.save_pricing_data("89631139", "v-lob", "12.12.2026",
                          {"prices": [("11.12.2026", 18.0)], "offers": [{"seller_name": "S", "price": 17.5}]},
                          True, True)
    assert svc.daily_pricing["89631139"]["v-lob"]["cardmarket"]["2026-12-11"] == 18.0
    assert svc.daily_pricing["89631139"]["v-lob"]["cardmarket"]["2025-08-27"] == 21.5
    assert svc.offers_pricing["89631139"]["v-lob"]["cardmarket"]["2026-12-12"] == {"offers": [{"seller_name": "S", "price": 17.5}]}
    chart = svc.history.latest(variant_id="v-lob", source="cardmarket-chart")
    assert chart[0]["price_type"] == "avg"


def test_validation_rejects_bad_points_and_flags_outliers(tmp_path):
    store = PriceHistoryStore(path=str(tmp_path / "h.json"), legacy_daily_path=str(tmp_path / "none1"),
                              legacy_offers_path=str(tmp_path / "none2"))
    good = {"subject": {"kind": "variant", "card_id": 1, "variant_id": "v"}, "source": "agent:price-scout",
            "currency": "eur", "price_type": "low", "observed_at": "2026-12-01", "price": 2.0,
            "condition": "Near Mint", "language": "de", "first_edition": True,
            "source_url": "https://example.test/p/1", "extra": {"seller": "fictional"}}
    bad = [
        dict(good, price=0), dict(good, price=-1), dict(good, price="abc"), dict(good, price=float("nan")),
        dict(good, currency="XXX"), dict(good, source="tcgplayer"), dict(good, source="agent:"),
        dict(good, observed_at="2999-01-01"), dict(good, observed_at="yesterday"),
        dict(good, subject={"kind": "variant", "card_id": 1}), dict(good, price_type="guess"),
        dict(good, source_url="javascript:alert(1)"), dict(good, first_edition="yes"),
    ]
    result = store.add_points([good, *bad, dict(good, observed_at="2026-12-02", price=50.0)])
    assert result["accepted"] == 2
    assert [r["index"] for r in result["rejected"]] == list(range(1, len(bad) + 1))
    assert result["outliers"] == [len(bad) + 1]

    [series] = store.query(card_id="1")
    assert series["source"] == "agent:price-scout" and series["currency"] == "EUR"
    assert series["language"] == "DE" and series["first_edition"] is True
    assert series["points"][0]["url"] == "https://example.test/p/1"
    assert series["points"][1]["flag"] == "outlier"

    # Same series and day: replaced (or kept with replace_same_day=False); identical: unchanged.
    assert store.add_points([dict(good, price=2.5)], replace_same_day=False)["unchanged"] == 1
    assert store.add_points([dict(good, price=2.5)])["accepted"] == 1
    assert store.add_points([dict(good, price=2.5)])["unchanged"] == 1
    assert store.latest(card_id="1", until="2026-12-01")[0]["point"]["p"] == 2.5


def test_set_and_sealed_product_subjects():
    point = normalize_point({"subject": {"kind": "set", "set_code": "lob", "product": "Booster-Box"},
                             "source": "manual", "currency": "USD", "observed_at": "2026-12-01", "price": 900})
    assert point["subject"] == {"kind": "set", "set_code": "LOB", "product": "booster-box"}
    sealed = normalize_point({"subject": {"kind": "product", "name": "Fictional Tin 2026"},
                              "source": "manual", "currency": "EUR", "observed_at": "2026-12-01", "price": 20})
    assert sealed["subject"]["name"] == "Fictional Tin 2026"
    with pytest.raises(PriceValidationError):
        normalize_point({"subject": {"kind": "set"}, "source": "manual", "currency": "EUR",
                         "observed_at": "2026-12-01", "price": 1})


def test_legacy_file_added_after_the_store_exists_is_imported_once(tmp_path):
    """R1-05: a legacy file copied in later (VPS -> Mac move) is imported, idempotently, by hash."""
    prices = tmp_path / "prices"
    prices.mkdir()
    daily, offers = prices / "daily_card_pricing.json", prices / "cardmarket_offers_pricing.json"
    svc = PricingService(str(daily), str(offers))
    svc.history.add_points([{"subject": {"kind": "variant", "card_id": "89631139", "variant_id": "v-lob"},
                             "source": "manual", "currency": "EUR", "price": 20.0, "observed_at": "2025-08-27"}])
    assert (prices / "price_history.json").exists()

    daily.write_text(json.dumps(LEGACY_DAILY))
    again = PricingService(str(daily), str(offers))
    view = again.daily_pricing
    assert view["46986414"]["v-sdy"]["tcgplayer"] == {"2025-09-01": 0.05}
    # Manual outranks the legacy value on the same day; both are kept in history.
    assert view["89631139"]["v-lob"]["cardmarket"]["2025-08-27"] == 20.0
    legacy = again.history.query(variant_id="v-lob", source="legacy-daily")
    assert len(legacy[0]["points"]) == 3
    entries = [e for e in audit.iter_entries() if e["entity_type"] == "price" and e["entity_id"] == "price_history"]
    assert len(entries) == 1 and entries[0]["action"] == "update"

    # Re-running adds nothing; a changed file only adds its new points.
    third = PricingService(str(daily), str(offers))
    assert len(third.history.query(variant_id="v-lob", source="legacy-daily")[0]["points"]) == 3
    changed = json.loads(json.dumps(LEGACY_DAILY))
    changed["89631139"]["v-lob"]["cardmarket"]["2026-06-01"] = 18.0
    daily.write_text(json.dumps(changed))
    fourth = PricingService(str(daily), str(offers))
    assert len(fourth.history.query(variant_id="v-lob", source="legacy-daily")[0]["points"]) == 4
    doc = json.loads((prices / "price_history.json").read_text())
    assert doc["migrated_from"]["daily_card_pricing.json"]["added"] == 1


def test_broken_legacy_file_is_skipped_not_fatal(tmp_path, caplog):
    prices = tmp_path / "prices"
    prices.mkdir()
    (prices / "daily_card_pricing.json").write_text("{not json")
    (prices / "cardmarket_offers_pricing.json").write_text(json.dumps(LEGACY_OFFERS))
    svc = PricingService(str(prices / "daily_card_pricing.json"), str(prices / "cardmarket_offers_pricing.json"))
    assert svc.offers_pricing == LEGACY_OFFERS
    assert "Skipping legacy price file" in caplog.text


def test_agent_and_ygoprodeck_eur_points_feed_the_screens_but_purchases_and_usd_do_not(tmp_path):
    """D1: newest EUR market point from any market source; never purchase or non-EUR points."""
    prices = tmp_path / "prices"
    svc = PricingService(str(prices / "daily_card_pricing.json"), str(prices / "cardmarket_offers_pricing.json"))
    subject = {"kind": "variant", "card_id": "89631139", "variant_id": "v-lob"}
    svc.history.add_points([
        {"subject": subject, "source": "ygoprodeck-cardmarket", "currency": "EUR", "price": 21.0, "observed_at": "2026-12-01"},
        {"subject": subject, "source": "agent:scout", "currency": "EUR", "price": 22.0, "observed_at": "2026-12-02",
         "price_type": "low"},
        {"subject": subject, "source": "cardmarket-purchase", "currency": "EUR", "price": 9.0, "observed_at": "2026-12-03",
         "price_type": "purchase"},
        {"subject": subject, "source": "ygoprodeck-setprice", "currency": "USD", "price": 30.0, "observed_at": "2026-12-04"},
    ])
    assert svc.daily_pricing["89631139"]["v-lob"]["cardmarket"] == {"2026-12-01": 21.0, "2026-12-02": 22.0}
    assert svc.describe_market_source(svc.market_price_info("89631139", "v-lob")) == "agent scout, 2026-12-02"


def test_outlier_is_judged_against_the_nearest_earlier_point(tmp_path):
    """R1-10: a backfilled old point is compared with its neighbour in time, not the newest one."""
    store = PriceHistoryStore(path=str(tmp_path / "h.json"), legacy_daily_path=str(tmp_path / "a"),
                              legacy_offers_path=str(tmp_path / "b"))
    subject = {"kind": "variant", "card_id": "1", "variant_id": "v"}
    base = {"subject": subject, "source": "manual", "currency": "EUR"}
    store.add_points([{**base, "price": 2.0, "observed_at": "2020-01-01"},
                      {**base, "price": 100.0, "observed_at": "2026-01-01"}])
    result = store.add_points([{**base, "price": 2.5, "observed_at": "2020-06-01"}])
    assert result["outliers"] == []
    result = store.add_points([{**base, "price": 30.0, "observed_at": "2020-07-01"}])
    assert result["outliers"] == [0]


def test_card_level_price_is_only_a_fallback_and_never_written_onto_printings(tmp_path):
    """D4 / R2-01: a 0.20 card-level YGOPRODeck price never replaces a printing's own 50.00."""
    from types import SimpleNamespace

    from src.core.utils import generate_variant_id

    prices = tmp_path / "prices"
    svc = PricingService(str(prices / "daily_card_pricing.json"), str(prices / "cardmarket_offers_pricing.json"))
    secret = generate_variant_id(14558127, "RA01-EN008", "Secret Rare", 14558127)
    common = generate_variant_id(14558127, "MACR-EN036", "Common", 14558127)
    svc.history.add_points([{"subject": {"kind": "variant", "card_id": "14558127", "variant_id": secret},
                             "source": "cardmarket-chart", "currency": "EUR", "price": 50.0,
                             "observed_at": "2026-12-17", "price_type": "avg"}])
    card = SimpleNamespace(
        id=14558127, card_images=[SimpleNamespace(id=14558127)],
        card_prices=[SimpleNamespace(cardmarket_price="0.20", tcgplayer_price=None)],
        card_sets=[SimpleNamespace(set_name="Test Set", set_code="RA01-EN008", set_rarity="Secret Rare", image_id=None,
                                   variant_id=None, set_price="0"),
                   SimpleNamespace(set_name="Test Set", set_code="MACR-EN036", set_rarity="Common", image_id=None,
                                   variant_id=None, set_price="0")],
    )
    svc.refresh_prices_from_ygoprodeck(SimpleNamespace(load_card_database_sync=lambda *a, **k: [card],
                                                       get_all_cards=lambda *a, **k: [card],
                                                       _cards_cache={"en": [card]}),
                                       language="en", snapshot_date="2026-12-18")

    # Stored once, on the card; no printing series gets a YGOPRODeck Cardmarket point.
    assert [s["subject"]["kind"] for s in svc.history.query(card_id="14558127", source="ygoprodeck-cardmarket")] == ["card"]
    assert svc.market_price("14558127", secret) == 50.0
    assert svc.market_price("14558127", common) == 0.2
    info = svc.market_price_info("14558127", common)
    assert info["card_level"] and "card-level" in svc.describe_market_source(info)
    assert "card-level" not in svc.describe_market_source(svc.market_price_info("14558127", secret))
    assert common not in svc.daily_pricing.get("14558127", {})
