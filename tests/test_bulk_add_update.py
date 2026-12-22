"""Bulk Add > Update All / Remove All on real collections."""

import asyncio

import pytest

from tests.page_env import copies, make, owned, pages, shown, stacks  # noqa: F401


def _bulk(pages, *entries):
    pages.pm.save_collection(make("A", owned(1, *entries), storages=["Binder", "Box"]), "a.json")

    async def opened(**state):
        page = (await pages.open("bulk_add", "a.json")).page
        page.state.update(state)
        page.api_card_map = {card.id: card for card in pages.cards}
        await page.refresh_collection_view_from_memory()
        return page

    return opened


def test_update_condition(pages):
    opened = _bulk(pages, {"quantity": 3})

    async def go():
        page = await opened(update_apply_cond=True, default_condition="Played")
        await page.process_batch_update(page.col_state["collection_filtered"])

    asyncio.run(go())
    assert [(e.quantity, e.condition) for e in stacks(pages.on_disk("a.json"))] == [(3, "Played")]
    assert pages.log.get_last_change("a.json")["type"] == "batch"


def test_update_language_changes_the_printing_and_condition(pages):
    opened = _bulk(pages, {"quantity": 1, "purchase_price": 4.0})

    async def go():
        page = await opened(update_apply_lang=True, default_language="DE", update_apply_cond=True,
                            default_condition="Poor")
        await page.process_batch_update(page.col_state["collection_filtered"])

    asyncio.run(go())
    (variant,) = pages.on_disk("a.json").cards[0].variants
    (entry,) = variant.entries
    assert (variant.set_code, entry.language, entry.condition, entry.purchase_price) == ("TST-DE001", "DE", "Poor", 4.0)


def test_no_update_needed(pages):
    opened = _bulk(pages, {"quantity": 1})

    async def go():
        page = await opened(update_apply_cond=True, default_condition="Near Mint")
        await page.process_batch_update(page.col_state["collection_filtered"])

    asyncio.run(go())
    assert pages.log.get_last_change("a.json") is None and "No cards required" in shown(pages.ui)


@pytest.mark.parametrize("applied", [
    {"update_apply_cond": True, "default_condition": "Played"},
    {"update_apply_storage": True, "default_storage": "Box"},
    {"update_apply_first": True, "default_first_ed": True},
])
def test_update_moves_a_stack_with_everything_it_knows(pages, applied):
    """Not doubled when it has a slot in a storage, and price, dates and value stay."""
    known = {"purchase_price": 7.5, "purchase_date": "2026-01-01", "scanned_at": "2026-01-02T00:00:00"}
    opened = _bulk(pages, {"quantity": 3, "storage_location": "Binder", "storage_position": "P1-S1", **known})

    async def go():
        page = await opened(**applied)
        await page.process_batch_update(page.col_state["collection_filtered"])
        (entry,) = stacks(pages.on_disk("a.json"))
        assert entry.quantity == 3 and {k: getattr(entry, k) for k in known} == known
        assert "Updated 1 entries" in shown(pages.ui)
        await page.undo_last_action()
        (entry,) = stacks(pages.on_disk("a.json"))
        assert (entry.quantity, entry.storage_location, entry.storage_position, entry.condition) == (
            3, "Binder", "P1-S1", "Near Mint")
        assert {k: getattr(entry, k) for k in known} == known

    asyncio.run(go())


def test_update_that_joins_stacks_keeps_the_total_cost_and_undo_separates_them(pages):
    opened = _bulk(pages, {"quantity": 1, "purchase_price": 10.0},
                   {"quantity": 1, "condition": "Played", "purchase_price": 2.0},
                   {"quantity": 2, "condition": "Poor"})

    async def go():
        page = await opened(update_apply_cond=True, default_condition="Played")
        await page.process_batch_update(page.col_state["collection_filtered"])
        (entry,) = stacks(pages.on_disk("a.json"))
        assert (entry.quantity, entry.priced_quantity, entry.purchase_price) == (4, 2, 6.0)
        await page.undo_last_action()

    asyncio.run(go())
    assert {e.condition: (e.quantity, e.purchase_price) for e in stacks(pages.on_disk("a.json"))} == {
        "Near Mint": (1, 10.0), "Played": (1, 2.0), "Poor": (2, None)}


def test_remove_takes_exactly_the_stack_in_the_storage_and_slot(pages):
    opened = _bulk(pages, {"quantity": 3, "storage_location": "Binder", "storage_position": "P1-S1"},
                   {"quantity": 2, "storage_location": "Binder", "storage_position": "P1-S2"}, {"quantity": 1})

    async def go():
        page = await opened()
        row = next(r for r in page.col_state["collection_filtered"] if r.storage_position == "P1-S1")
        await page.process_batch_remove([row])
        assert sorted(e.quantity for e in stacks(pages.on_disk("a.json"))) == [1, 2]
        await page.undo_last_action()

    asyncio.run(go())
    assert copies(pages.on_disk("a.json")) == 6


def test_a_batch_acts_on_the_list_the_user_confirmed(pages, monkeypatch):
    """Changing the filter while the confirmation is open must not widen the batch."""
    opened = _bulk(pages, {"quantity": 1}, {"quantity": 1, "condition": "Played"})

    async def go():
        page = await opened(update_apply_first=True, default_first_ed=True)
        page.col_state["filter_condition"] = ["Played"]
        await page.apply_collection_filters()
        buttons = {}
        pages.ui.button.side_effect = lambda label="", **k: buttons.setdefault(label, k.get("on_click")) and pages.ui
        await page.on_update_all_click()
        await page.reset_collection_filters()
        confirm = [fn for label, fn in buttons.items() if label != "Cancel" and fn][-1]
        await confirm()

    asyncio.run(go())
    assert {e.condition: e.first_edition for e in stacks(pages.on_disk("a.json"))} == {
        "Near Mint": False, "Played": True}


def test_undo_does_not_crash_when_the_page_is_gone(pages):
    opened = _bulk(pages, {"quantity": 1})

    async def go():
        page = await opened(update_apply_cond=True, default_condition="Played")
        await page.process_batch_update(page.col_state["collection_filtered"])
        pages.ui.notify.side_effect = RuntimeError("The parent element this slot belongs to has been deleted.")
        await page.undo_last_action()
        assert not page.undoing

    asyncio.run(go())
    assert stacks(pages.on_disk("a.json"))[0].condition == "Near Mint"


def test_adding_a_card_makes_its_printing_known_to_the_catalog(pages):
    opened = _bulk(pages, {"quantity": 1})

    async def go():
        page = await opened()
        page.state["library_cards"] = pages.cards
        await page.apply_library_filters()
        await page.add_card_to_collection(page.state["library_filtered"][0], "DE", "Near Mint", False, 1)
        await page.flush_pending_save()

    asyncio.run(go())
    call = pages.catalog.ensure_card_variant.await_args.kwargs
    assert (call["card_id"], call["set_code"], call["language"]) == (1, "TST-DE001", "en")
    assert copies(pages.on_disk("a.json")) == 2
