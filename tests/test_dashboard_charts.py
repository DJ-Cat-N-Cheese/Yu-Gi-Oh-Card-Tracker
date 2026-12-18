from src.ui import dashboard


def test_pie_data_sorts_by_value_descending():
    data = dashboard.pie_data({'Rare': 5, 'Common': 20, 'Super Rare': 12})

    assert [d['name'] for d in data] == ['Common', 'Super Rare', 'Rare']
    assert [d['value'] for d in data] == [20, 12, 5]


def test_pie_data_keeps_small_distributions_intact():
    distribution = {f'Rarity {i}': i for i in range(1, dashboard.MAX_PIE_SLICES + 2)}

    data = dashboard.pie_data(distribution)

    assert len(data) == len(distribution)
    assert not any(d['name'].startswith('Other') for d in data)


def test_pie_data_folds_long_tail_into_other():
    # 12 categories: the 8 biggest stay, the remaining 4 collapse into one slice.
    distribution = {f'Rarity {i}': i for i in range(1, 13)}

    data = dashboard.pie_data(distribution)

    assert len(data) == dashboard.MAX_PIE_SLICES + 1
    assert data[-1]['name'] == 'Other (4)'
    assert data[-1]['value'] == 1 + 2 + 3 + 4
    # Nothing is lost or double counted.
    assert sum(d['value'] for d in data) == sum(distribution.values())


def test_pie_data_handles_empty_distribution():
    assert dashboard.pie_data({}) == []


def test_dashboard_value_uses_the_collection_page_price_rules(tmp_path, monkeypatch):
    """#588: the dashboard priced every variant without a daily price at EUR 0.02, so its
    total disagreed with the Collection page (which falls back to the set price)."""
    import asyncio

    from src.core.models import ApiCard, ApiCardImage, ApiCardSet, Collection, CollectionCard, CollectionEntry, CollectionVariant
    from src.core.persistence import PersistenceManager
    from src.services import pricing_service as pricing_module
    from src.ui.collection import get_display_price_for_variant

    card = ApiCard(
        id=1, name="Blue-Eyes White Dragon", type="Normal Monster", frameType="normal", desc="d",
        card_images=[ApiCardImage(id=1, image_url="u", image_url_small="s")],
        card_sets=[ApiCardSet(set_name="LOB", set_code="LOB-001", set_rarity="Ultra Rare", set_price="12.50",
                              variant_id="v-lob-001")],
    )
    variant_id = "v-lob-001"
    pm = PersistenceManager(data_dir=str(tmp_path), decks_dir=str(tmp_path / "decks"))
    pm.save_collection(Collection(name="Main", cards=[CollectionCard(card_id=1, name=card.name, variants=[
        CollectionVariant(variant_id=variant_id, set_code="LOB-001", rarity="Ultra Rare", image_id=1,
                          entries=[CollectionEntry(condition="Near Mint", language="EN", first_edition=False, quantity=3)])])]),
        "main.json")

    async def load_card_database(language="en"):
        return [card]

    async def get_database_counts(language="en"):
        return 1, 1

    async def immediate(func, *args, **kwargs):
        return func(*args, **kwargs)

    monkeypatch.setattr(dashboard, "persistence", pm)
    monkeypatch.setattr(dashboard.ygo_service, "load_card_database", load_card_database)
    monkeypatch.setattr(dashboard.ygo_service, "get_database_counts", get_database_counts)
    monkeypatch.setattr(dashboard.run, "io_bound", immediate, raising=False)
    monkeypatch.setattr(pricing_module.pricing_service, "daily_pricing", {})

    stats, _, _ = asyncio.run(dashboard.load_dashboard_data("main.json"))
    expected = get_display_price_for_variant(card, variant_id, "LOB-001", "Ultra Rare", 1) * 3
    assert expected == 37.5
    assert stats["total_value"] == expected
