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
    assert svc.daily_pricing == LEGACY_DAILY
    assert svc.offers_pricing == LEGACY_OFFERS

    store_file = legacy_dir / "price_history.json"
    doc = json.loads(store_file.read_text())
    assert doc["schema_version"] == 1
    assert doc["migrated_from"]["daily_card_pricing.json"] == {"points": 6}
    assert doc["migrated_from"]["cardmarket_offers_pricing.json"] == {"offers": 2}
    # Legacy files are left untouched as a backup.
    assert json.loads((legacy_dir / "daily_card_pricing.json").read_text()) == LEGACY_DAILY

    # A fresh process reads the store (not the legacy files) and sees the same data.
    (legacy_dir / "daily_card_pricing.json").unlink()
    again = PricingService(str(legacy_dir / "daily_card_pricing.json"), str(legacy_dir / "cardmarket_offers_pricing.json"))
    assert again.daily_pricing == LEGACY_DAILY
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
