"""Sealed products, opening them over weeks, matching scanned cards, corrections and their cost."""

import pytest

from src.api.ledger_views import OpeningResultOut
from src.services.ledger.book import LedgerError
from src.services.ledger.model import Transaction
from src.services.ledger.service import ConflictError, LedgerService, NotFoundError
from src.services.price_history import PriceHistoryStore
from src.services.sealed import matching, scan_target
from src.services.sealed.openings import (
    Assignment, FinishOpening, IncompleteOpening, MissingValues, OpeningChange, OpeningService, StartOpening,
)
from src.services.sealed.prices import HistoryPrices
from src.services.sealed.products import FixedCard, ProductInput, ProductService, SealedProduct
from src.services.sealed.yugioh import code_language, set_prefix
from tests.ledger_helpers import card, tx, world  # noqa: F401


def decide(world, one, preferred=None, ref=None):
    return world.openings.suggest([(one, ref)], preferred_id=preferred)[0]


def progress(world, opening_id):
    return world.view(opening_id).result.progress


# ------------------------------------------------------------------------------ products


def test_contents_are_never_guessed_and_remembered_once_entered(world):
    product_id = world.product(packs=None, cards=None)
    product = world.products.get(product_id)
    assert product.missing_values() == ["packs_per_box", "cards_per_pack"]
    assert product.origin == {"set_codes": "owner", "fixed_count": "product type"}
    world.stock(product_id, 2)
    with pytest.raises(MissingValues) as error:
        world.start(product_id)
    assert error.value.fields == ["packs_per_box", "cards_per_pack"]
    world.start(product_id, packs=24, cards_per_pack=9)
    product = world.products.get(product_id)
    assert (product.packs_per_box, product.cards_per_pack, product.origin["packs_per_box"]) == (24, 9, "owner")
    assert progress(world, world.start(product_id)).expected == 216  # not asked again


def test_catalog_values_are_used_and_marked_but_the_owner_wins(world):
    class Catalog:
        def details(self, data):
            return {"packs_per_box": 24, "cards_per_pack": 5}

    products = ProductService(world.ledger, Catalog())
    made = products.create(ProductInput(name="Known Box", type="booster_box", set_codes=["tde-en001"], cards_per_pack=9))
    product = products.get(made.result["id"])
    assert (product.set_codes, product.packs_per_box, product.cards_per_pack) == (["TDE"], 24, 9)
    assert (product.origin["packs_per_box"], product.origin["cards_per_pack"]) == ("catalog", "owner")
    with pytest.raises(ConflictError):
        products.create(ProductInput(name="known  box", type="booster_box"))


def test_stock_and_state_come_from_the_ledger(world):
    product_id = world.product()
    world.stock(product_id, 3, "30.00")
    world.stock(product_id, 1, None)
    world.ledger.record(tx("sell", {"item": world.products.get(product_id).item(), "quantity": 1, "amount": "15.00"},
                           date="2026-12-06"))
    first, second = world.start(product_id), world.start(product_id)
    world.openings.finish(first, accept_unrecorded=True)
    [row] = world.products.stock(day="2026-12-22")
    assert (row.sealed, row.opening, row.opened, row.sold) == (1, 1, 1, 1)
    assert (row.known_cost, row.unknown_cost_copies) == (None, 1)
    assert row.price.confidence == "none"
    with pytest.raises(ConflictError):
        world.products.delete(product_id)
    world.openings.cancel(second)
    assert world.products.stock(day="2026-12-22")[0].sealed == 2


def test_opening_needs_a_copy_that_was_already_bought(world):
    product_id = world.product()
    with pytest.raises(ConflictError, match="no sealed copy"):
        world.start(product_id)
    world.stock(product_id, date="2026-12-10")
    with pytest.raises(ConflictError, match="after the opening day"):
        world.start(product_id, date="2026-12-05")


def test_a_case_becomes_boxes_that_share_its_cost(world):
    box = world.product()
    case = world.products.create(ProductInput(name="Test Case", type="case", boxes_per_case=3,
                                              contains_product_id=box)).result["id"]
    world.stock(case, 1, "100.00")
    unpacked = world.openings.unpack_case(case, date="2026-12-02").result["id"]
    lots = [lot for lot in world.ledger.lots(key=box)]
    assert [lot.cost for lot in lots] == [3334, 3333, 3333]
    opening = world.start(box)
    assert world.view(opening).result.cost == 3334
    with pytest.raises(ConflictError):  # one of its boxes is open
        world.openings.cancel(unpacked)
    world.openings.cancel(opening)
    world.openings.cancel(unpacked)
    assert world.ledger.book().balance()["in_stock"] == 10000


# ------------------------------------------------------------------------------ the owner's example


def test_open_a_box_scan_three_packs_and_continue_after_a_restart(world):
    opening = world.running_box(name="Amazing Test Box", packs=24, cards=9)
    results = world.assign(*(card(n) for n in range(1, 28)))
    assert {r.status for r in results} == {"assigned"}
    assert [r.pack for r in results] == [1] * 9 + [2] * 9 + [3] * 9
    now = progress(world, opening)
    assert (now.units_done, now.units_unopened, now.cards_left, now.current_unit) == (3, 21, 189, 4)

    later = OpeningService(LedgerService(world.path))  # weeks later, after a restart
    found = later.suggest([(card(30), "later-1")])[0]
    assert (found.decision, found.opening_id, found.unit) == ("auto", opening, 4)
    assert any("Pack 4 of 24" in r for r in found.reasons)


# ------------------------------------------------------------------------------ matching


def test_no_fit_is_an_ordinary_card(world):
    opening = world.running_box(packs=1, cards=1)
    assert decide(world, card(1, "XYZ")).decision == "none"
    german = decide(world, card(1, region="DE"))
    assert german.decision == "none" and "the card is DE" in german.rejected[0].reason
    world.assign(card(1))
    full = decide(world, card(2))
    assert full.decision == "none" and "already recorded" in full.rejected[0].reason
    [result] = world.assign(card(2))
    assert result.status == "ordinary" and len(world.view(opening).pulls) == 1


def test_two_boxes_of_one_set_ask_and_suggest_the_one_used_last(world):
    product_id = world.product()
    world.stock(product_id, 2, "24.00")
    first, second = world.start(product_id), world.start(product_id)
    assert decide(world, card(1)).opening_id == second
    pack = [Assignment(card=card(n), source_ref=f"x{n}", opening_id=first) for n in range(11, 15)]
    world.openings.assign(pack)  # one full pack: none is in progress now
    found = decide(world, card(2))
    assert (found.decision, found.opening_id) == ("choose", first)
    assert [c.opening_id for c in found.candidates] == [first, second]
    assert found.candidates[0].likelihood > found.candidates[1].likelihood
    [result] = world.assign(card(2))
    assert result.status == "needs_choice" and result.suggestion.opening_id == first
    assert len(world.view(first).pulls) == 4  # nothing recorded without the owner
    # Once the owner says which box they are scanning into, it goes there.
    assert decide(world, card(2), preferred=second).decision == "auto"
    assert world.assign(card(2), preferred=second)[0].opening_id == second
    # That pack is in progress now, so its next cards need no question.
    assert (decide(world, card(3)).decision, decide(world, card(3)).opening_id) == ("auto", second)


def test_language_tells_two_boxes_apart(world):
    product_id = world.product()
    world.stock(product_id, 1, "12.00", language="EN")
    world.stock(product_id, 1, "12.00", language="DE")
    english, german = world.start(product_id, language="EN"), world.start(product_id, language="DE")
    assert decide(world, card(1, region="DE")).opening_id == german
    assert (decide(world, card(1)).decision, decide(world, card(1)).opening_id) == ("auto", english)
    # A code without a language does not say; the scanner's language decides, otherwise the owner.
    old = card(1, region="")
    assert decide(world, old).decision == "choose"
    assert decide(world, card(1, region="", language="DE")).opening_id == german


def test_language_is_learned_when_the_box_does_not_say(world):
    opening = world.running_box(language=None)
    world.assign(card(1, region="DE"), card(2, region="DE"), card(3, region="DE"))
    odd = decide(world, card(4))
    assert odd.decision == "choose" and "recorded so far are DE" in " ".join(odd.reasons)
    assert decide(world, card(4, region="DE")).decision == "auto"
    world.openings.change(opening, OpeningChange(language="DE"))
    assert decide(world, card(4)).decision == "none"


@pytest.mark.parametrize("how", ["bought", "counted"])
def test_a_single_the_owner_already_has_is_no_reason_to_ask(world, how):
    opening = world.running_box()
    single = {"item": card(1).item(), "quantity": 1}
    world.ledger.record(tx("buy", {**single, "amount": "3.00"}) if how == "bought"
                        else tx("adjust", {**single, "reason": "opening_balance"}))
    found = decide(world, card(1))
    assert found.decision == "auto" and not found.orders
    assert world.assign(card(1))[0].opening_id == opening
    # The scan is another physical card: the single stays, with its own cost.
    lots = world.ledger.lots(key=card(1).item().key)
    assert [lot.remaining for lot in lots] == [1, 1]
    assert lots[0].cost == (300 if how == "bought" else None)


def order(world, *numbers, copies=1, **more):
    lines = [{"item": card(n).item(), "quantity": copies, "amount": "3.00", "expected": copies} for n in numbers]
    return world.ledger.record(tx("buy", *lines, counterparty="Fictional Cards", **more)).result["id"]


def test_an_ordered_copy_is_asked_about_unless_a_pack_is_in_progress(world):
    before = order(world, 1)
    opening = world.running_box()
    found = decide(world, card(1))
    assert (found.decision, found.preselected) == ("choose", "opening")  # the box was opened after the order
    assert "Also expected from an order: 1 copy (Fictional Cards" in found.reasons[-1]
    assert world.assign(card(1))[0].status == "needs_choice"
    order(world, 2)
    assert decide(world, card(2)).preselected == "order"  # ordered after the box was opened
    assert decide(world, card(1), preferred=opening).decision == "auto"
    assert decide(world, card(3)).decision == "auto"

    world.assign(card(3))  # a pack is in progress now
    found = decide(world, card(1))
    assert found.decision == "auto" and found.orders[0].lot_id == f"{before}:1"
    [result] = world.assign(card(1))
    assert result.opening_id == opening and world.ledger.lots(key=card(1).item().key)[0].expected == 1

    # One tap: it was the ordered copy after all. And back.
    ref = f"scan-{world.refs}"
    world.openings.release([ref], order_lot_id=f"{before}:1")
    [lot] = world.ledger.lots(key=card(1).item().key)
    assert (lot.expected, lot.remaining, len(world.view(opening).pulls)) == (0, 1, 1)
    assert decide(world, card(1), ref=ref).decision == "from_order"
    assert world.openings.assign([Assignment(card=card(1), source_ref=ref)])[1][0].status == "from_order"
    world.openings.assign([Assignment(card=card(1), source_ref=ref, opening_id=opening)])
    assert world.ledger.lots(key=card(1).item().key)[0].expected == 1 and len(world.view(opening).pulls) == 2


def test_ordered_copies_are_counted_one_by_one(world):
    bought = order(world, 1, copies=2)
    lot = f"{bought}:1"
    world.running_box()
    german = decide(world, card(1, region="DE"))
    assert german.decision == "none" and not german.orders  # another language is another copy
    given = [Assignment(card=card(1), source_ref=r, order_lot_id=lot) for r in ("a", "b", "c")]
    with pytest.raises(ConflictError, match="expected"):
        world.openings.assign(given)
    world.openings.assign(given[:1])
    world.openings.assign(given[:1])  # the same scan again
    assert world.ledger.lots()[0].expected == 1
    with pytest.raises(ConflictError, match="Test Card 1"):
        world.openings.assign([Assignment(card=card(2), source_ref="z", order_lot_id=lot)])
    # The other copy never came: it is not expected any more.
    world.ledger.record(tx("adjust", {"item": card(1).item(), "quantity": 1, "reason": "not_sent", "amount": "1.50"}))
    assert [(x.expected, x.on_hand) for x in world.ledger.lots(kind="card")] == [(0, 1)]
    assert world.ledger.receive(bought).result["copies"] == 0
    with pytest.raises(ConflictError, match="only 0 copies"):
        world.ledger.receive(bought, {"1": 1})
    with pytest.raises(ConflictError, match="is expected from this purchase any more"):
        world.openings.assign([Assignment(card=card(1), source_ref="b", order_lot_id=lot)])


def test_a_box_still_marked_as_sealed_is_mentioned_never_used(world):
    product_id = world.product()
    world.stock(product_id, 2)
    found = decide(world, card(1))
    assert found.decision == "none"
    assert [(c.product_id, c.copies, c.language) for c in found.closed] == [(product_id, 2, "EN")]
    assert world.assign(card(1))[0].status == "ordinary"
    assert not decide(world, card(1, region="DE")).closed and not decide(world, card(1, prefix="OTH")).closed


def test_the_box_being_scanned_is_remembered_for_every_device(world):
    product_id = world.product()
    world.stock(product_id, 2, "24.00")
    first, second = world.start(product_id), world.start(product_id)
    assert decide(world, card(1)).decision == "choose"
    world.openings.scan_into(first)
    elsewhere = OpeningService(world.ledger)
    assert elsewhere.suggest([(card(1), None)])[0].opening_id == first
    assert world.assign(card(1))[0].opening_id == first
    assert decide(world, card(1), preferred=second).opening_id == second
    world.openings.finish(first, accept_unrecorded=True)
    assert world.openings.scanning_into() is None
    with pytest.raises(ConflictError):
        world.openings.scan_into(first)


def test_a_chosen_box_that_does_not_fit_always_asks_and_says_why(world):
    product_id = world.product(packs=1, cards=2)
    world.stock(product_id, 3, "36.00")
    chosen, other = world.start(product_id), world.start(product_id)
    world.assign(card(20), opening_id=other)  # a pack in progress would otherwise decide by itself
    placed = world.assign(card(1), card(2), card(3), preferred=chosen)  # the third card is one too many
    assert [r.status for r in placed] == ["assigned", "assigned", "needs_choice"]
    assert "every card of this product is already recorded" in placed[2].suggestion.reasons[0].lower()
    assert placed[2].suggestion.opening_id == other  # offered, not taken
    foreign = decide(world, card(1, "XYZ"), preferred=chosen)
    assert foreign.decision == "choose" and not foreign.candidates and "cards of XYZ" in foreign.reasons[0]
    world.openings.finish(chosen)
    for gone in (chosen, "nonsense"):
        found = decide(world, card(3), preferred=gone)
        assert found.decision == "choose" and "not open (any more)" in found.reasons[0]
        assert world.assign(card(3), preferred=gone)[0].status == "needs_choice"
    # The remembered choice is asked about in the same way while that box is full.
    third = world.start(product_id)
    world.openings.scan_into(third)
    assert [s.decision for s in world.openings.suggest([(card(n), None) for n in (4, 5, 6)])] == ["auto", "auto", "choose"]
    assert len(world.view(other).pulls) == 1


def test_a_scan_that_was_taken_out_is_never_claimed_again_by_itself(world):
    opening = world.running_box()
    world.assign(card(1), card(2))
    world.openings.release(["scan-1"])
    for service in (world.openings, OpeningService(LedgerService(world.path))):
        [found] = service.suggest([(card(1), "scan-1")])
        assert (found.decision, found.preselected, found.opening_id) == ("choose", None, opening)
        assert "before" in found.reasons[0]
    again = [Assignment(card=card(1), source_ref="scan-1")]
    assert world.openings.assign(again)[1][0].status == "needs_choice"
    world.openings.assign([again[0].model_copy(update={"opening_id": opening})])  # the owner may
    assert len(world.view(opening).pulls) == 2
    world.openings.cancel(opening)
    world.start(world.products.stock()[0].product.id)
    assert decide(world, card(2), ref="scan-2").decision == "choose"
    assert decide(world, card(2), ref="scan-new").decision == "auto"


def test_the_same_card_twice_in_a_pack_is_recorded_with_a_hint(world):
    opening = world.running_box()
    first, second = world.assign(card(1), card(1))
    assert (first.warnings, first.twin_id) == ([], None)
    assert second.status == "assigned" and second.twin_id == first.pull_id and "already in pack 1" in second.warnings[0]
    assert decide(world, card(1)).twin_id and decide(world, card(1)).decision == "auto"
    world.openings.release([second.pull_id])
    assert len(world.view(opening).pulls) == 1
    world.assign(card(2), card(3), card(4))
    assert decide(world, card(1)).twin_id is None  # the next pack may well hold it again


@pytest.mark.parametrize("entered, region, language", [("GB", "EN", "EN"), ("CN", "SC", "ZH"), ("TC", "TC", "ZH"), ("AE", "AE", "AE")])
def test_a_box_language_has_one_name_whatever_was_entered(world, entered, region, language):
    opening = world.running_box(language=entered)
    assert world.view(opening).transaction.open.plan["language"] == language
    assert decide(world, card(1, region=region)).decision == "auto"
    assert decide(world, card(1, region="DE")).decision == "none"


def test_an_unpacked_case_holds_no_cards(world):
    box = world.product()
    case = world.products.create(ProductInput(name="Case", type="case", boxes_per_case=3, contains_product_id=box)).result["id"]
    world.stock(case, 1, "90.00")
    unpacked = world.openings.unpack_case(case, date="2026-12-02").result["id"]
    opening = world.start(box)
    world.assign(card(1), opening_id=opening)
    before = dict(world.ledger.journal.records)
    for attempt in (lambda: world.assign(card(2), opening_id=unpacked), lambda: world.openings.move(["scan-1"], unpacked),
                    lambda: world.openings.change(unpacked, OpeningChange(packs=5)), lambda: world.openings.reopen(unpacked),
                    lambda: world.openings.set_pack(unpacked, 0), lambda: world.openings.tick_fixed(unpacked)):
        with pytest.raises(ConflictError, match="only be cancelled"):
            attempt()
    assert world.ledger.journal.records == before and len(world.view(unpacked).pulls) == 3
    world.openings.cancel(opening)
    world.openings.cancel(unpacked)
    assert world.ledger.lots(key=case)[0].remaining == 1


def test_a_list_of_contents_can_be_entered_after_opening(world):
    deck = dict(name="Test Deck", type="structure_deck", set_codes=["TSD"])
    product_id = world.products.create(ProductInput(**deck, fixed_count=4)).result["id"]
    world.stock(product_id)
    opening = world.start(product_id)
    world.assign(card(1, "TSD"), card(9, "TSD"))
    with pytest.raises(ConflictError, match="no list of contents"):
        world.openings.change(opening, OpeningChange(contents_from_product=True))
    contents = [FixedCard(item=card(1, "TSD").item(), quantity=2), FixedCard(item=card(2, "TSD").item())]
    world.products.update(product_id, ProductInput(**deck, fixed_cards=contents))
    world.openings.change(opening, OpeningChange(contents_from_product=True))
    view = world.view(opening)
    assert sorted(str(p.slot) for p in view.pulls) == ["0", "None"]  # card 9 is not on the list: an extra card
    assert (view.result.progress.fixed.count, view.result.progress.fixed.size, view.result.progress.fixed_extra) == (1, 3, 1)
    world.ledger.undo()
    world.openings.tick_fixed(opening)  # ticking off asks for the list by itself
    assert world.view(opening).result.progress.fixed.count == 3 and len(world.view(opening).pulls) == 4


def test_a_forgotten_choice_ends_by_itself(world, monkeypatch):
    opening = world.running_box()
    world.openings.scan_into(opening)
    assert world.openings.scanning_into() == opening
    now = scan_target.time.time()
    monkeypatch.setattr(scan_target.time, "time", lambda: now + 13 * 3600)
    assert world.openings.scanning_into() is None


def test_a_scan_counts_once(world):
    opening = world.running_box()
    given = [Assignment(card=card(1), source_ref="s1")]
    world.openings.assign(given)
    assert world.openings.assign(given)[1][0].status == "already_assigned"
    assert decide(world, card(1), ref="s1").decision == "assigned"
    assert len(world.view(opening).pulls) == 1
    with pytest.raises(ValueError, match="source_ref"):
        world.openings.assign([Assignment(card=card(2))])


def test_preview_of_many_cards_fills_packs_in_order(world):
    world.running_box(packs=2, cards=2)
    found = world.openings.suggest([(card(n), None) for n in range(1, 6)])
    assert [(s.decision, s.unit) for s in found] == [("auto", 1), ("auto", 1), ("auto", 2), ("auto", 2), ("none", None)]
    assert not world.ledger.records("pull", Transaction)


def test_set_codes():
    assert [code_language(c) for c in ("TDE-EN001", "TDE-G001", "TDE-001", "TDE-AE001", "TDE-ENSE1")] == [
        "EN", "DE", None, "AE", "EN"]
    assert set_prefix("tde-en001") == "TDE"


# ------------------------------------------------------------------------------ packs that differ


def test_packs_with_more_or_fewer_cards(world):
    opening = world.running_box(packs=3, cards=3)
    world.assign(card(1), card(2))
    world.openings.set_pack(opening, 1, actual_cards=2)  # it really had two
    now = progress(world, opening)
    assert (now.expected, now.cards_left, now.current_unit) == (8, 6, 2)
    world.assign(card(3), card(4), card(5))
    [extra] = world.assign(card(6), opening_id=opening, pack=2)
    assert "4 cards instead of 3" in extra.warnings[0]
    assert (progress(world, opening).expected, progress(world, opening).cards_left) == (9, 3)
    world.assign(card(7))
    world.openings.set_pack(opening, 3)  # two cards were not scanned
    now = progress(world, opening)
    assert (now.complete, now.cards_not_recorded, now.cards_left) == (True, 2, 0)
    assert decide(world, card(8)).decision == "none"
    world.openings.set_pack(opening, 3, closed=False)
    assert decide(world, card(8)).unit == 3
    with pytest.raises(ConflictError):
        world.openings.set_pack(opening, 4)
    with pytest.raises(ConflictError, match="has only 3 packs"):
        world.assign(card(9), opening_id=opening, pack=4)


def test_unknown_pack_size_is_counted_pack_by_pack(world):
    product_id = world.product(packs=2, cards=None)
    world.stock(product_id)
    opening = world.start(product_id, allow_unknown=True)
    world.assign(card(1), card(2), card(3))
    now = progress(world, opening)
    assert (now.current_unit, now.cards_left, now.expected) == (1, None, None)
    assert world.view(opening).result.recorded_cost == 600  # one of two packs started
    world.openings.set_pack(opening, 1, actual_cards=3)
    world.assign(card(4))
    assert world.view(opening).pulls[-1].unit == 2
    with pytest.raises(IncompleteOpening, match="unknown number of cards"):
        world.openings.finish(opening)


def test_a_hole_in_an_earlier_pack_is_filled_last(world):
    opening = world.running_box(packs=2, cards=2)
    world.assign(card(1), card(2), card(3))
    world.openings.release(["scan-1"])
    assert decide(world, card(4)).unit == 2
    world.assign(card(4))
    assert decide(world, card(5)).unit == 1
    world.assign(card(5))
    assert progress(world, opening).complete


# ------------------------------------------------------------------------------ fixed contents


def structure_deck(world, **more):
    fixed = [FixedCard(item=card(1, "TSD").item(), quantity=1), FixedCard(item=card(2, "TSD").item(), quantity=3)]
    product_id = world.products.create(ProductInput(name="Test Structure Deck", type="structure_deck",
                                                    set_codes=["TSD"], fixed_cards=fixed, **more)).result["id"]
    world.stock(product_id, 1, "10.00")
    return world.start(product_id)


def test_structure_deck_is_ticked_off_or_scanned(world):
    opening = structure_deck(world)
    assert world.assign(card(2, "TSD"))[0].pack == 0
    assert decide(world, card(3, "TSD")).decision == "none"  # not on the list
    world.openings.tick_fixed(opening, {"1": 1})
    with pytest.raises(ConflictError, match="only 1 left"):
        world.openings.tick_fixed(opening, {"1": 2})
    world.openings.tick_fixed(opening)
    assert progress(world, opening).complete and len(world.view(opening).pulls) == 4
    assert decide(world, card(2, "TSD")).decision == "none"
    world.openings.finish(opening)
    assert [p.assigned_by for p in world.view(opening).pulls].count("checklist") == 3
    assert sum(world.view(opening).costs.values()) == 1000


def test_a_german_deck_matches_the_same_list(world):
    opening = structure_deck(world)
    world.openings.change(opening, OpeningChange(language="DE"))
    assert decide(world, card(2, "TSD", "DE")).slot == "1"


def test_bonus_packs_and_promos(world):
    promo = [FixedCard(item=card(1, "TPR").item())]
    opening = world.running_box(name="Test Tin", type="tin", sets=("TDE", "TDF"), packs=2, cards=2, fixed_cards=promo)
    assert [r.pack for r in world.assign(card(1, "TPR"), card(5), card(6, "TDF"))] == [0, 1, 1]
    assert decide(world, card(1, "TPR")).decision == "none"
    assert progress(world, opening).expected == 5
    [odd] = world.assign(card(9, "TPR"), opening_id=opening, pack=0)  # another promo than listed
    assert "extra card" in " ".join(odd.warnings) and progress(world, opening).expected == 6


def test_deck_without_a_list_matches_by_set(world):
    opening = world.running_box(name="Deck", type="starter_deck", sets=("TSS",), packs=None, cards=None, fixed_count=2)
    world.assign(card(1, "TSS"), card(2, "TSS"))
    assert decide(world, card(3, "TSS")).decision == "none" and progress(world, opening).complete


# ------------------------------------------------------------------------------ corrections


def test_move_release_and_undo_take_count_and_cost_along(world):
    product_id = world.product(packs=1, cards=4)
    world.stock(product_id, 1, "4.00")
    world.stock(product_id, 1, "8.00", date="2026-12-02")
    cheap, dear = world.start(product_id), world.start(product_id)
    world.assign(card(1), card(2), opening_id=cheap)
    assert (world.view(cheap).result.recorded_cost, world.view(dear).result.recorded_cost) == (200, 0)
    world.openings.move(["scan-1", "scan-2"], dear)
    assert (world.view(cheap).result.recorded_cost, world.view(dear).result.recorded_cost) == (0, 400)
    assert {p.assigned_by for p in world.view(dear).pulls} == {"owner"}
    world.ledger.undo()
    assert len(world.view(cheap).pulls) == 2
    world.openings.release(["scan-1", "scan-2"])
    assert world.view(cheap).result.unopened_cost == 400
    with pytest.raises(NotFoundError):
        world.openings.release(["scan-1"])
    assert world.assign(card(1), opening_id=dear)[0].status == "assigned"


def test_a_wrongly_read_card_can_be_corrected(world):
    world.prices.cents = {"1001": 100, "1002": 900}
    opening = world.running_box()
    world.assign(card(1))
    pull = world.view(opening).pulls[0].id
    world.openings.correct_card(pull, card=card(2))
    [fixed] = world.view(opening).pulls
    assert fixed.id == pull and fixed.item.info["set_code"] == "TDE-EN002" and fixed.valuation.amount == 900
    assert "does not look like" in world.openings.correct_card(pull, card=card(1, "XYZ")).warnings[0]
    world.openings.correct_card(pull, value="1.23")
    world.openings.correct_card(pull, card=card(1))  # the owner's value stays
    assert world.view(opening).pulls[0].valuation.amount == 123


def test_releasing_a_sold_card_makes_the_cost_of_that_sale_unknown(world):
    opening = world.running_box(packs=1, cards=2)
    world.assign(card(1), card(2))
    world.openings.finish(opening)
    sale = world.ledger.record(tx("sell", {"item": card(1).item(), "quantity": 1, "amount": "9.00"},
                                  date="2026-12-20")).result["id"]
    assert world.ledger.book().movements[0].cost == 600
    result = world.openings.release(["scan-1"])
    assert "cost of that sale is now unknown" in result.warnings[0]
    assert world.ledger.get(sale).lines[0].unknown_quantity == 1
    assert world.ledger.book().movements[0].cost is None
    world.ledger.undo()
    assert world.ledger.book().movements[0].cost == 600


# ------------------------------------------------------------------------------ cost, calculated by hand


def test_cost_while_running_and_after_finishing_early(world):
    # Box 12.00 with 3 packs of 4. Opening-day values 5.00, 1.00 and 0.30.
    world.prices.cents = {"1001": 500, "1002": 100, "1003": 30}
    opening = world.running_box()
    world.assign(card(1), card(2), card(3))

    # Running: 3 of 12 cards carry 3.00, spread 500 : 100 : 30; 9.00 stays with the rest.
    view = world.view(opening)
    assert list(view.costs.values()) == [238, 48, 14]
    assert (view.result.unopened_cost, view.result.provisional) == (900, True)

    with pytest.raises(IncompleteOpening) as error:
        world.openings.finish(opening)
    assert (error.value.packs, error.value.cards) == (2, 1)
    world.openings.finish(opening, accept_unrecorded=True, date="2026-12-20")

    # Finished: two of three packs were never recorded and keep 8.00. The missing card of pack 1
    # counts with the median value 1.00, so 4.00 is spread 500 : 100 : 30 : 100.
    view = world.view(opening)
    assert list(view.costs.values()) == [274, 55, 16]
    assert (view.result.unopened_cost, view.result.unrecorded_cost, view.result.unrecorded_cards) == (800, 55, 1)
    assert not view.result.provisional

    # A correction afterwards settles again: one card less recorded, one more not recorded.
    world.openings.release(["scan-3"])
    view = world.view(opening)
    # Median of 5.00 and 1.00 is the lower one: 500 : 100 : 2 x 100 over 4.00.
    assert list(view.costs.values()) == [250, 50] and view.result.unrecorded_cost == 100


def tin(world, total="20.00", **more):
    """A tin with 3 packs of 9 cards and a promo that is worth 20.00."""
    world.prices.cents["1001"] = 2000
    return world.running_box(**{**dict(name="Test Tin", type="tin", packs=3, cards=9, total=total,
                                       fixed_cards=[FixedCard(item=card(1, "TPR").item())]), **more})


def test_a_promo_and_the_packs_share_the_cost_by_number_of_cards(world):
    # No price for a loose pack: 1 promo and 27 cards. 20.00 / 28 = 0.71, the packs keep 19.29.
    opening = tin(world)
    world.assign(card(1, "TPR"))
    result = world.view(opening).result
    assert (result.recorded_cost, result.unopened_cost, result.fixed_cost) == (71, 1929, 71)
    world.openings.finish(opening, accept_unrecorded=True)
    result = world.view(opening).result
    assert (result.recorded_cost, result.unopened_cost, result.unrecorded_cost) == (71, 1929, 0)


def test_a_promo_and_the_packs_share_the_cost_by_value_if_both_have_a_price(world):
    # Promo 20.00, three packs of 4.00 = 12.00: the promo carries 20 / 32 of 20.00 = 12.50, each pack 2.50.
    pack = world.product(name="Test Pack", type="booster_pack", packs=1, cards=9)
    world.prices.cents = {pack: 400, "1002": 100, "1003": 300}
    opening = tin(world)
    world.assign(card(1, "TPR"))
    view = world.view(opening)
    assert (view.result.recorded_cost, view.result.unopened_cost) == (1250, 750)
    world.assign(card(2), card(3))  # 2 of 27 cards: 7.50 * 2 / 27 = 0.56, spread 1 : 3
    assert sorted(world.view(opening).costs.values()) == [14, 42, 1250]
    world.openings.take_packs(opening, 2)
    world.openings.finish(opening, accept_unrecorded=True)
    result = world.view(opening).result
    assert (result.fixed_cost, result.taken_cost, result.recorded_cost + result.unrecorded_cost) == (1250, 500, 1500)
    # The owner knows the pack was worth 20.00: 20 to 60, so the promo carries 5.00.
    world.openings.change(opening, OpeningChange(pack_value="20.00"))
    assert world.view(opening).result.fixed_cost == 500
    # "Every card counts the same" means just that.
    world.openings.change(opening, OpeningChange(method="equal"))
    assert world.view(opening).result.fixed_cost == 71


def test_a_promo_does_not_carry_everything_when_the_pack_size_is_unknown(world):
    promo = [FixedCard(item=card(1, "TPR").item())]
    product_id = world.product(name="Test Tin", type="tin", packs=3, cards=None, fixed_cards=promo)
    world.stock(product_id, total="20.00")
    opening = world.start(product_id, allow_unknown=True)
    world.assign(card(1, "TPR"))
    result = world.view(opening).result  # nothing says what a pack is worth: no share is made up
    assert (result.recorded_cost, result.unopened_cost, result.not_shared, result.split_rule) == (None, None, 2000, "unknown")
    world.assign(*[card(n) for n in range(2, 7)])  # the fullest pack has 5 cards: 1 to 15
    result = world.view(opening).result
    assert (result.fixed_cost, result.unopened_cost, result.split_rule) == (125, 1250, "fullest_pack")


def unknown_tin(world):
    product_id = world.product(name="Test Tin", type="tin", packs=3, cards=None,
                               fixed_cards=[FixedCard(item=card(1, "TPR").item())])
    world.stock(product_id, total="20.00")
    opening = world.start(product_id, allow_unknown=True)
    world.assign(card(1, "TPR"))
    return product_id, opening


def test_finishing_asks_for_the_cards_per_pack_instead_of_making_them_up(world):
    # A tin for 20.00: a promo and 3 packs. With 9 cards per pack the promo is 1 of 28 cards: 0.71.
    _, opening = unknown_tin(world)
    view = world.view(opening)
    assert view.result.provisional and list(view.costs.values()) == [None]
    with pytest.raises(MissingValues) as caught:
        world.openings.finish(opening, FinishOpening(packs_left="not_scanned"))
    assert caught.value.fields == ["cards_per_pack"] and not world.view(opening).transaction.open.finished
    # Nobody knows: the total stays right, the split is named as unknown, and nothing gets an invented cost.
    done = world.openings.finish(opening, FinishOpening(packs_left="not_scanned", accept_unknown_split=True))
    view = world.view(opening)
    assert "cards per pack are unknown" in done.warnings[0] and view.result.split_rule == "unknown"
    assert (view.result.cost, view.result.not_shared, view.result.recorded_cost, view.result.fixed_cost) == (2000, 2000, None, None)
    assert list(view.costs.values()) == [None]
    book = world.ledger.book()
    assert "cards per pack" in book.lots[view.pulls[0].id].unknown_reason
    assert (book.balance()["acquired"], book.balance()["not_shared"], book.balance()["difference"]) == (2000, 2000, 0)
    # The number arrives later, or with the finishing.
    world.openings.change(opening, OpeningChange(cards_per_pack=9))
    result = world.view(opening).result
    assert (result.fixed_cost, result.unopened_cost, result.not_shared, result.split_rule) == (71, 1929, 0, "cards")
    world.openings.change(opening, OpeningChange(cards_per_pack=None))
    world.openings.reopen(opening)
    world.openings.finish(opening, FinishOpening(packs_left="not_scanned", cards_per_pack=9))
    assert world.view(opening).result.fixed_cost == 71


def test_the_cards_per_pack_come_from_the_product_if_they_are_known_there_by_now(world):
    product_id, opening = unknown_tin(world)
    known = world.products.get(product_id)
    world.ledger.run("test", lambda d: d.put("product", product_id, known.model_copy(update={"cards_per_pack": 9})) or {})
    done = world.openings.finish(opening, FinishOpening(packs_left="not_scanned"))
    assert not done.warnings and world.view(opening).result.fixed_cost == 71


def test_packs_that_were_all_taken_out_do_not_get_an_invented_cost_either(world):
    _, opening = unknown_tin(world)
    world.openings.take_packs(opening, 3)
    view = world.view(opening)
    assert (view.result.taken_cost, view.result.not_shared, set(view.costs.values())) == (None, 2000, {None})
    with pytest.raises(MissingValues):
        world.openings.finish(opening)


def test_a_finished_opening_without_its_promo_is_shared_by_cards_not_by_value(world):
    # One of two promos was never recorded, so the value of the promos is not known: 20.00 by cards, 2 to 27 = 1.38.
    pack = world.product(name="Test Pack", type="booster_pack", packs=1, cards=9)
    world.prices.cents = {pack: 400}
    opening = tin(world, fixed_cards=[FixedCard(item=card(1, "TPR").item()), FixedCard(item=card(2, "TPR").item())])
    world.assign(card(1, "TPR"))
    assert (world.view(opening).result.fixed_cost, world.view(opening).result.split_rule) == (138, "cards")
    world.openings.finish(opening, accept_unrecorded=True)
    result = world.view(opening).result
    assert (result.fixed_cost, result.unopened_cost, result.unrecorded_cost, result.split_rule) == (138, 1862, 69, "cards")


def test_the_cost_of_a_pack_taken_out_is_provisional_while_a_promo_can_still_move_it(world):
    # 20.00 for a promo and 3 packs. A pack is taken out and sold for 5.00 before the promo is recorded.
    pack = world.product(name="Test Pack", type="booster_pack", packs=1, cards=9)
    world.prices.cents = {pack: 400}
    opening = tin(world)
    [taken] = world.openings.take_packs(opening, 1).result["pull_ids"]
    world.ledger.record(tx("sell", {"item": world.view(opening).pulls[0].item, "quantity": 1, "amount": "5.00",
                                    "sources": [{"lot": taken, "quantity": 1}]}, date="2026-12-06"))

    def sold():
        book = world.ledger.book()
        return book.lots[taken].provisional, book.movements[0].provisional, book.movements[0].result

    assert sold() == (True, True, 500 - 643)
    world.assign(card(1, "TPR"))
    assert sold() == (True, True, 500 - 250)
    world.openings.finish(opening, accept_unrecorded=True)
    assert sold() == (False, False, 250)


def test_an_extra_promo_looks_up_what_a_loose_pack_is_worth(world):
    # A box for 100.00, 24 packs, no fixed contents. An extra promo of 50.00 turns up; a pack is worth 4.00.
    pack = world.product(name="Test Pack", type="booster_pack", packs=1, cards=9)
    world.prices.cents = {pack: 400, "1001": 5000}
    box = world.product(packs=24, cards=9)
    world.stock(box, quantity=2, total="200.00")
    opening, other = world.start(box), world.start(box)
    assert world.view(opening).transaction.open.unit_valuation is None
    world.assign(card(1), opening_id=opening, pack=0)
    result = world.view(opening).result
    assert (result.fixed_cost, result.split_rule) == (3425, "value")  # 50 / (50 + 96)
    world.assign(card(1), opening_id=other, pack=1)
    world.openings.move([world.view(other).pulls[0].id], other, pack=0)
    assert world.view(other).result.fixed_cost == 3425


def test_unknown_missing_cards_are_never_counted_as_none(world):
    # 20.00 for 2 packs of unknown size; 2 cards of the first pack recorded.
    product_id = world.product(packs=2, cards=None)
    world.stock(product_id, total="20.00")
    opening = world.start(product_id, allow_unknown=True)
    world.assign(card(1), card(2))
    with pytest.raises(IncompleteOpening, match="unknown number of cards"):
        world.openings.finish(opening, FinishOpening(packs_left="not_scanned"))
    done = world.openings.finish(opening, accept_unrecorded=True)
    result = world.view(opening).result
    assert "Nobody knows" in done.warnings[0]
    assert (result.recorded_cost, result.unopened_cost, result.unrecorded_cost, result.unrecorded_cards) == (1000, 1000, None, None)
    assert world.ledger.book().balance()["difference"] == 0
    world.openings.reopen(opening)
    done = world.openings.finish(opening, FinishOpening(packs_left="not_scanned", missing_cards=3, accept_missing_cards=True))
    result = world.view(opening).result
    assert not done.warnings and (result.recorded_cost, result.unrecorded_cost, result.unrecorded_cards) == (400, 600, 3)


def test_a_refund_belongs_to_the_product_not_to_a_card_from_it(world):
    opening = world.running_box()
    world.assign(card(1))
    pull, lot = world.view(opening).pulls[0], world.view(opening).result.lot

    def refund(item, source):
        world.ledger.record(tx("adjust", {"item": item, "quantity": 0, "amount": "3.00", "reason": "refund",
                                          "sources": [{"lot": source, "quantity": 0}]}))

    with pytest.raises(LedgerError, match=f"record the refund on the product .{lot}"):
        refund(pull.item, pull.id)
    refund(world.view(opening).transaction.lines[0].item, lot)
    assert world.view(opening).result.cost == 900
    world.prices.cents = {"1002": 100000}
    assert world.assign(card(2))[0].status == "assigned"


def test_correcting_a_misread_card_corrects_its_sale(world):
    opening = world.running_box(packs=1, cards=3)
    world.assign(card(1), card(1), card(2))
    world.openings.finish(opening)
    sale = world.ledger.record(tx("sell", {"item": card(1).item(), "quantity": 2, "amount": "9.01"}, date="2026-12-20"),
                               ).result["id"]
    wrong = world.ledger.get(sale).lines[0].sources[0].lot
    changed = world.openings.correct_card(wrong, card=card(7))
    assert "sale of 2026-12-20 was corrected" in changed.warnings[0]
    rows = [(l.item.info["set_code"], l.quantity, l.amount, l.sources[0].lot) for l in world.ledger.get(sale).lines]
    assert rows[1] == ("TDE-EN007", 1, 451, wrong) and rows[0][:3] == ("TDE-EN001", 1, 450)
    assert sum(m.proceeds for m in world.ledger.book().movements) == 901
    world.openings.correct_card(wrong, card=card(8))  # now a line of its own
    assert [l.item.info["set_code"] for l in world.ledger.get(sale).lines] == ["TDE-EN001", "TDE-EN008"]
    world.ledger.undo()
    world.ledger.undo()
    assert [l.quantity for l in world.ledger.get(sale).lines] == [2]


def test_no_finish_before_the_opening_day(world):
    opening = world.running_box()
    with pytest.raises(ConflictError, match="began on 2026-12-05"):
        world.openings.finish(opening, accept_unrecorded=True, date="2026-12-04")
    world.openings.finish(opening, accept_unrecorded=True, date="2026-12-06")
    with pytest.raises(ConflictError, match="finished on 2026-12-06"):
        world.openings.change(opening, OpeningChange(date="2026-12-07"))


def test_cards_without_a_price_count_with_the_median(world):
    world.prices.cents = {"1001": 700, "1002": 200, "1003": 100}
    opening = world.running_box(packs=1, cards=4)
    world.assign(card(1), card(2), card(3), card(4))
    world.openings.finish(opening)
    # 700 : 200 : 100 : 200 of 12.00
    assert list(world.view(opening).costs.values()) == [700, 200, 100, 200]
    assert world.view(opening).result.unpriced_cards == 1
    world.openings.change(opening, OpeningChange(method="equal"))
    assert list(world.view(opening).costs.values()) == [300] * 4


def test_unknown_box_cost_stays_unknown_until_entered(world):
    product_id = world.product(packs=1, cards=1)
    bought = world.stock(product_id, 1, None)
    opening = world.start(product_id)
    world.assign(card(1))
    assert list(world.view(opening).costs.values()) == [None]
    old = world.ledger.get(bought).lines[0]
    world.ledger.update(bought, tx("adjust", {"id": "1", "item": old.item, "quantity": 1, "amount": "7.00",
                                              "reason": "opening_balance"}))
    assert list(world.view(opening).costs.values()) == [700]


def test_opening_day_values_are_frozen(world):
    world.prices.cents = {"1001": 500}
    opening = world.running_box()
    world.assign(card(1))
    assert world.prices.asked == [(card(1).item().key, "2026-12-05")]  # the opening day, not today
    world.prices.cents = {"1001": 9999}
    world.assign(card(2))
    kept = world.view(opening).pulls[0].valuation
    assert (kept.amount, kept.rule, kept.sources[0]["source"]) == (500, "test-1", "fictional")


# ------------------------------------------------------------------------------ prices


def test_price_combines_sources_and_says_how_sure_it_is(tmp_path):
    store = PriceHistoryStore(path=str(tmp_path / "p.json"), legacy_daily_path=str(tmp_path / "a"),
                              legacy_offers_path=str(tmp_path / "b"))
    item = card(1).item()
    subject = {"kind": "variant", "card_id": "1001", "variant_id": item.info["variant_id"]}

    def add(source, price, day, **more):
        store.add_points([{"subject": subject, "source": source, "currency": "EUR", "price_type": "trend",
                           "observed_at": day, "price": price, **more}])

    prices = HistoryPrices(lambda: store)
    assert (prices.quote(item, "2026-12-10").amount, prices.quote(item, "2026-12-10").confidence) == (None, "none")
    store.add_points([{"subject": {"kind": "card", "card_id": "1001"}, "source": "manual", "currency": "EUR",
                       "price_type": "trend", "observed_at": "2026-12-10", "price": 1.5}])
    general = prices.quote(item, "2026-12-10")
    assert (general.amount, general.confidence) == (150, "low") and "in general" in general.notes[0]
    add("cardmarket-priceguide", 2.0, "2026-12-08")
    assert prices.quote(item, "2026-12-10").confidence == "medium"
    add("manual", 2.4, "2026-12-09")
    add("cardmarket-purchase", 99, "2026-12-09", price_type="purchase")
    both = prices.quote(item, "2026-12-10")
    assert (both.amount, both.low, both.high, both.confidence, both.rule) == (200, 200, 240, "high", "history-1")
    assert [s["source"] for s in both.sources] == ["cardmarket-priceguide", "manual"]
    assert prices.quote(item, "2026-12-07").amount is None or prices.quote(item, "2026-12-07").confidence == "low"
    old = prices.quote(item, "2026-12-25")
    assert old.confidence == "low" and "Oldest price" in old.notes[0]
    assert prices.quote(item, "2027-03-01").amount is None


def test_suggest_never_writes(world):
    world.running_box()
    size = len(world.ledger.journal.operations)
    decide(world, card(1))
    assert len(world.ledger.journal.operations) == size


def test_place_reports_the_reason_for_an_unfit_card(world):
    opening = world.running_box()
    state = matching.OpeningState.build(world.ledger.get(opening), [])
    assert matching.place(state, card(1, "XYZ")) == (None, None, "It does not contain cards of XYZ.")


# ------------------------------------------------------------------------------ packs taken out


def costs(world, opening):
    result = world.view(opening).result
    return result.recorded_cost, result.unopened_cost, result.unrecorded_cost, result.taken_cost


def test_unopened_packs_leave_as_sealed_stock_with_their_cost(world):
    opening = world.running_box(total="10.00", packs=3, cards=2)
    world.assign(card(1), card(2))
    assert costs(world, opening) == (333, 667, 0, 0)
    world.openings.take_packs(opening, 2)
    assert costs(world, opening) == (333, 0, 0, 667)
    view = world.view(opening)
    assert view.result.progress.complete and view.result.progress.units_total == 1
    pack = next(row for row in world.products.stock() if row.product.type == "booster_pack")
    assert (pack.sealed, pack.known_cost, pack.product.cards_per_pack, pack.product.set_codes) == (2, 667, 2, ["TDE"])
    # Such a pack can be sold or opened like any other.
    world.ledger.record(tx("sell", {"item": pack.product.item("EN"), "quantity": 1, "amount": "5.00"}, date="2026-12-06"))
    loose = world.start(pack.product.id, date="2026-12-07")
    assert world.view(loose).result.cost == 333 and world.view(loose).transaction.open.units_total == 1
    assert world.ledger.book().balance()["difference"] == 0
    with pytest.raises(ConflictError, match="0 packs"):
        world.openings.return_packs(opening, 1)
    with pytest.raises(ConflictError):
        world.openings.cancel(opening)


def test_packs_can_be_put_back_and_counts_stay_possible(world):
    opening = world.running_box(packs=3, cards=2)
    world.assign(card(1))
    with pytest.raises(ConflictError, match="only 2 packs"):
        world.openings.take_packs(opening, 3)
    world.openings.take_packs(opening, 2)
    with pytest.raises(ConflictError, match="taken out"):
        world.openings.change(opening, OpeningChange(packs=2))
    with pytest.raises(ConflictError, match="only 1 pack"):
        world.assign(card(2), opening_id=opening, pack=3)
    world.openings.return_packs(opening, 1)
    assert world.view(opening).result.progress.units_unopened == 1
    world.ledger.undo()
    assert world.view(opening).result.progress.units_unopened == 0


def test_taking_packs_out_of_a_finished_box_does_not_move_the_cards_cost(world):
    world.prices.cents = {"1001": 100, "1002": 250}
    opening = world.running_box(total="10.01", packs=3, cards=2)
    world.assign(card(1), card(2))
    world.openings.finish(opening, accept_unrecorded=True)
    before, held = world.view(opening).costs, world.view(opening).result.unopened_cost
    world.openings.take_packs(opening, 1)
    after = world.view(opening)
    assert {k: after.costs[k] for k in before} == before
    assert after.result.taken_cost + after.result.unopened_cost == held


@pytest.mark.parametrize("left, sealed, sold, gone", [("keep_sealed", 2, 0, 0), ("sold", 0, 2, 0), ("given_away", 0, 0, 2),
                                                      ("not_scanned", 0, 0, 0)])
def test_finishing_early_says_what_became_of_the_other_packs(world, left, sealed, sold, gone):
    opening = world.running_box(total="9.00", packs=3, cards=1)
    world.assign(card(1))
    with pytest.raises(IncompleteOpening):
        world.openings.finish(opening)
    if left == "sold":
        with pytest.raises(ValueError, match="sold for"):
            world.openings.finish(opening, FinishOpening(packs_left=left))
    outcome = world.openings.finish(opening, FinishOpening(packs_left=left, sold_for="7.00" if left == "sold" else None))
    assert costs(world, opening) == ((300, 600, 0, 0) if left == "not_scanned" else (300, 0, 0, 600))
    packs = [row for row in world.products.stock() if row.product.type == "booster_pack"]
    assert [(r.sealed, r.sold, r.gone) for r in packs] == ([(sealed, sold, gone)] if left != "not_scanned" else [])
    if left == "sold":
        assert sum(m.result for m in world.ledger.book().movements) == 100
    world.ledger.undo(outcome.operation_id)  # one step back takes everything back
    assert not world.view(opening).transaction.open.finished
    assert world.view(opening).result.progress.units_unopened == 2


def test_an_estimate_is_marked_and_replaced_when_the_price_arrives(world):
    world.prices.cents = {"1001": 100, "1002": 300}
    opening = world.running_box(total="12.00", packs=1, cards=3)
    world.assign(card(1), card(2), card(3))
    view = world.view(opening)
    third = next(p.id for p in view.pulls if p.item.label.startswith("Test Card 3"))
    assert view.estimated == {third} and (view.result.estimate, view.costs[third]) == (100, 240)
    world.prices.cents["1003"] = 200
    assert world.openings.refresh_prices() == 1 and world.openings.refresh_prices() == 0
    view = world.view(opening)
    assert not view.estimated and view.result.estimate is None and view.costs[third] == 400

    world.openings.release([third])
    del world.prices.cents["1003"]
    world.assign(card(3))
    world.prices.cents["1003"] = 200
    world.openings.finish(opening)  # looks once more before settling
    assert world.view(opening).result.unpriced_cards == 0


def test_a_finished_opening_is_settled_again_only_on_request(world):
    world.prices.cents = {"1001": 100}
    opening = world.running_box(total="12.00", packs=1, cards=2)
    world.assign(card(1), card(2))
    world.openings.finish(opening)
    world.prices.cents["1002"] = 300
    assert world.openings.refresh_prices() == 0 and world.view(opening).result.estimate == 100
    with pytest.raises(ConflictError, match="asked for"):
        world.openings.update_prices(opening)
    world.openings.update_prices(opening, resettle=True)
    assert sorted(world.view(opening).costs.values()) == [300, 900]


def test_without_any_price_every_card_counts_the_same_and_nothing_is_an_estimate(world):
    opening = world.running_box(total="9.00", packs=1, cards=3)
    world.assign(card(1), card(2), card(3))
    view = world.view(opening)
    assert set(view.costs.values()) == {300}
    assert not view.result.by_value and view.result.estimate is None and view.result.unpriced_cards == 3


def test_a_box_still_on_its_way_is_neither_owned_nor_opened(world):
    product_id = world.product()
    item = world.products.get(product_id).item("EN")
    bought = world.ledger.record(tx("buy", {"item": item, "quantity": 3, "amount": "10.00", "expected": 2})).result["id"]
    row = world.products.stock()[0]
    assert (row.sealed, row.expected, row.known_cost) == (1, 2, 334)
    balance = world.ledger.book().balance()
    assert (balance["in_stock"], balance["on_the_way"], balance["difference"]) == (334, 666, 0)
    world.start(product_id)
    with pytest.raises(ConflictError, match="still on its way"):
        world.start(product_id)
    assert (world.products.stock()[0].sealed, world.ledger.book().balance()["in_stock"]) == (0, 0)
    world.ledger.receive(bought)
    assert (world.products.stock()[0].sealed, world.products.stock()[0].known_cost) == (2, 666)
    world.start(product_id)


def test_each_closed_pack_gets_its_own_answer(world):
    opening = world.running_box(total="9.00", packs=9, cards=1)
    world.assign(card(1))
    def finish(packs, **more):
        return world.openings.finish(opening, FinishOpening(packs=packs, **more))
    for packs, more, error in (({"kept": 7}, {}, "8 packs not opened yet, but the answer is for 7"), ({"kept": 9}, {}, "for 9"),
                               ({"kept": 6, "sold": 2}, {}, "sold for")):
        with pytest.raises(ValueError, match=error):
            finish(packs, **more)
    assert not world.view(opening).transaction.open.finished
    outcome = finish({"kept": 2, "not_scanned": 1, "sold": 2, "given_away": 1, "lost": 2}, sold_for="3.00")
    assert costs(world, opening) == (100, 100, 0, 700)
    (row,) = [row for row in world.products.stock() if row.product.type == "booster_pack"]
    assert (row.sealed, row.sold, row.gone) == (2, 2, 3)
    moves = [(m.type, m.quantity, m.result) for m in world.ledger.book().movements]
    assert sum(quantity for _, quantity, _ in moves) == 5 and sum(result for *_, result in moves) == 100 - 300
    reasons = sorted((tx.lines[0].reason or tx.type, tx.lines[0].quantity) for tx in world.ledger.list() if tx.id in outcome.result["transaction_ids"])
    assert reasons == [("given_away", 1), ("lost", 2), ("sell", 2)]
    world.ledger.undo(outcome.operation_id)  # one step back takes everything back
    assert world.view(opening).result.progress.units_unopened == 8 and not world.ledger.book().movements


@pytest.mark.parametrize("wrong", [{"packs_left": "sold", "packs": {"sold": 1}, "sold_for": "1"}, {"packs": {"kept": 1}, "sold_for": "1"},
                                   {"packs": {"kept": -1}}, {"packs": {"eaten": 1}}])
def test_answers_that_contradict_each_other_are_refused(wrong):
    with pytest.raises(ValueError):
        FinishOpening(**wrong)


def test_closed_packs_have_a_value_today_only_if_there_is_a_price(world, monkeypatch):
    opening = world.running_box(total="9.00", packs=3, cards=1)
    world.assign(card(1))
    closed = world.view(opening).closed
    assert (closed.value.amount, closed.by_share) == (None, False)  # not known, never 0
    box = world.view(opening).transaction.open.plan["product_id"]
    world.prices.cents[box] = 1000
    closed = world.view(opening).closed
    assert (closed.value.amount, closed.by_share) == (667, True)
    world.openings.take_packs(opening, 1)
    pack = next(row.product for row in world.products.stock() if row.product.type == "booster_pack")
    world.prices.cents[pack.id] = 450
    closed = world.view(opening).closed
    assert (closed.value.amount, closed.by_share) == (450, False)  # one is left; a loose pack has its own price
    world.openings.finish(opening, FinishOpening(packs={"kept": 1}))
    assert world.view(opening).closed is None


def test_the_place_of_a_product_stays_with_an_old_client_and_a_patch_empties_it(world):
    """``PATCH`` came on another branch, where null empties a field. Fails if both are joined so that the place comes back."""
    whole = {"name": "Test Box", "type": "booster_box", "set_codes": ["TDE"], "packs_per_box": 3, "cards_per_pack": 4}
    made = world.products.create(ProductInput(**whole, stored_in="shelf")).result["id"]
    world.products.update(made, ProductInput(**whole, note="changed"))
    assert (world.products.get(made).stored_in, world.products.get(made).note) == ("shelf", "changed")
    if hasattr(world.products, "patch"):
        from src.services.sealed import products

        world.products.patch(made, products.ProductPatch(note="again"))
        assert world.products.get(made).stored_in == "shelf"
        world.products.patch(made, products.ProductPatch(stored_in=None))
        assert not world.products.get(made).stored_in
    else:
        world.products.update(made, ProductInput(**whole, stored_in=""))
        assert not world.products.get(made).stored_in


def test_an_opening_holds_a_pack_or_cards_that_lie_in_every_copy(world):  # noqa: F811
    box = world.product("Test Defenders Box", packs=24, fixed_count=0)
    world.stock(box)
    with pytest.raises(ValueError, match="at least one pack"):
        world.openings.start(StartOpening(product_id=box, date="2026-12-05", packs=0))
    assert next(one for one in world.products.stock(with_prices=False) if one.product.id == box).sealed == 1
    deck = world.product("Test Defenders Deck", packs=0, fixed_count=40, type="structure_deck")
    world.stock(deck)
    world.openings.start(StartOpening(product_id=deck, date="2026-12-05"))


def test_an_opening_that_never_was_leaves_no_single_pack_behind(world):
    opening = tin(world)
    world.ledger.record(tx("expense", {"label": "Sleeves", "amount": "2.00"}))  # an entry whose line names no item
    before = set(world.ledger.records("product", SealedProduct))
    world.openings.take_packs(opening, 2)
    assert len(world.ledger.records("product", SealedProduct)) == len(before) + 1
    world.openings.cancel(opening)
    after = world.ledger.records("product", SealedProduct)
    assert set(after) == before and all(one.contains_product_id is None for one in after.values())


def test_a_single_pack_that_was_there_before_stays_when_an_opening_never_was(world):
    pack = world.product(name="Test Pack", type="booster_pack", packs=1, cards=9)
    opening = tin(world)
    world.openings.take_packs(opening, 2)
    world.openings.cancel(opening)
    assert pack in world.ledger.records("product", SealedProduct)


def test_packs_taken_out_are_nothing_that_was_pulled(world):
    opening = tin(world)
    world.openings.take_packs(opening, 2)
    assert OpeningResultOut.of(world.view(opening)).pulled_value == "0.00"
