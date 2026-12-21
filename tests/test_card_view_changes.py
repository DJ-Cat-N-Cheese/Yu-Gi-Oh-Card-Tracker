"""Removing copies from the card view, whatever storage they are in, and Bulk Add
filters: the "All" buttons act on exactly the cards shown."""

import asyncio

import pytest

from tests.page_env import CODE, VARIANT, api_card, make, owned, pages, shown, stacks  # noqa: F401


def change(pages, entries, quantity, mode="SET", kind="collection", storage=None):  # noqa: F811
    pages.pm.save_collection(make("A", owned(1, *entries), storages=["Box", "Binder"]), "a.json")

    async def nothing(*args):
        pass

    async def go():
        page = (await pages.open(kind, "a.json")).page
        page.load_set_details = nothing
        save = page.save_card_change if kind == "collection" else page.handle_card_save
        await save(api_card(), CODE, "Common", "EN", quantity, "Near Mint", False, 1, VARIANT, mode,
                   storage_location=storage)
        await page.flush_pending_save()

    asyncio.run(go())
    return {(e.storage_location, e.storage_position): e.quantity for e in stacks(pages.on_disk("a.json"))}


IN_TWO = [{"quantity": 2, "storage_location": "Box"}, {"quantity": 1, "storage_location": "Binder"}]


@pytest.mark.parametrize("kind", ["collection", "browse_sets"])
def test_remove_takes_the_copies_from_their_only_storage_and_slot(pages, kind):  # noqa: F811
    assert change(pages, [{"quantity": 2, "storage_location": "Box", "storage_position": "P1"}], 0, kind=kind) == {}


@pytest.mark.parametrize("kind", ["collection", "browse_sets"])
def test_remove_asks_for_the_storage_if_copies_are_in_several(pages, kind):  # noqa: F811
    assert change(pages, IN_TWO, 0, kind=kind) == {("Box", None): 2, ("Binder", None): 1}
    assert "Choose the storage first" in shown(pages.ui)
    assert pages.log.get_last_change("a.json") is None


def test_remove_in_the_chosen_storage_leaves_the_others(pages):  # noqa: F811
    assert change(pages, IN_TWO, 0, storage="Box") == {("Binder", None): 1}


def test_subtracting_copies_works_across_slots(pages):  # noqa: F811
    entries = [{"quantity": 1, "storage_location": "Box", "storage_position": p} for p in ("P1", "P2", "P3")]
    assert sum(change(pages, entries, -2, mode="ADD", storage="Box").values()) == 1


def test_setting_the_same_quantity_says_that_nothing_changed(pages):  # noqa: F811
    assert change(pages, [{"quantity": 2}], 2) == {(None, None): 2}
    assert "Nothing changed" in shown(pages.ui)


# ------------------------------------------------------------------ Bulk Add filters


def bulk(pages, run):  # noqa: F811
    pages.cards[:] = [
        api_card(1, "Low", atk=100, level=4, **{"def": 0}),
        api_card(2, "High", codes=("TST-EN002",), atk=3000, level=8, **{"def": 2500}),
        api_card(3, "Trick", codes=("TST-EN003",), type="Spell Card", frameType="spell")]
    pages.pm.save_collection(make(
        "A", owned(1, {"quantity": 1, "storage_location": "Box"}), owned(2, {"quantity": 5}, code="TST-EN002"),
        owned(3, {"quantity": 1, "language": "DE", "condition": "Played"}, code="TST-EN003"), storages=["Box"]),
        "a.json")

    async def go():
        page = (await pages.open("bulk_add", "a.json")).page
        page.state["library_cards"] = pages.cards
        page.api_card_map = {c.id: c for c in pages.cards}
        await page.refresh_collection_view_from_memory()
        await run(page)

    asyncio.run(go())


@pytest.mark.parametrize("filters, expected", [
    ({"filter_atk_min": 2500}, [2]), ({"filter_atk_max": 200}, [1]), ({"filter_def_min": 1}, [2]),
    ({"filter_level": 4}, [1]), ({"filter_ownership_min": 3}, [2]), ({"filter_ownership_max": 2}, [1, 3]),
    ({"filter_price_min": 5.0}, []), ({"filter_condition": ["Played"]}, [3]), ({"filter_owned_lang": "DE"}, [3]),
    ({"filter_storage": ["Box"]}, [1]), ({"filter_card_type": ["Spell"]}, [3]), ({}, [1, 2, 3]),
])
def test_remove_all_removes_exactly_the_cards_the_filter_shows(pages, filters, expected):  # noqa: F811
    async def run(page):
        page.col_state.update(filters)
        await page.apply_collection_filters()
        rows = page.col_state["collection_filtered"]
        assert sorted(r.api_card.id for r in rows) == expected
        assert page.is_collection_filtered() == bool(filters)
        await page.process_batch_remove(rows)
        assert sorted(c.card_id for c in pages.on_disk("a.json").cards) == [i for i in (1, 2, 3) if i not in expected]

    bulk(pages, run)


@pytest.mark.parametrize("filters, expected", [
    ({"filter_atk_min": 2500}, [2]), ({"filter_level": 8}, [2]), ({}, [1, 2, 3])])
def test_library_filters_shown_are_applied(pages, filters, expected):  # noqa: F811
    async def run(page):
        page.state.update(filters)
        await page.apply_library_filters()
        assert sorted(e.api_card.id for e in page.state["library_filtered"]) == expected
        assert page.is_library_filtered() == bool(filters)

    bulk(pages, run)


def test_reset_clears_every_filter_and_an_empty_search_box_is_no_filter(pages):  # noqa: F811
    async def run(page):
        page.col_state.update(filter_storage=["Other"], filter_atk_min=9, search_text=None)
        page.state.update(library_search_text=None)
        await page.apply_collection_filters()
        await page.apply_library_filters()
        assert page.is_collection_filtered() and not page.is_library_filtered()
        await page.reset_collection_filters()
        assert len(page.col_state["collection_filtered"]) == 3 and not page.is_collection_filtered()

    bulk(pages, run)
