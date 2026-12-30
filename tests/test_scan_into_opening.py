"""Scanning with an open product: one operation per card in collection and ledger, undo, retries, places kept."""

import random
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

from src.core import audit as history
from src.core.actor_context import Actor, acting_as
from src.core.models import Collection, CollectionCard, CollectionEntry, CollectionVariant, StorageDefinition
from src.services import operations, scan_into_opening as module
from src.services.ledger.book import LedgerError
from src.services.ledger.service import ConflictError, NotFoundError, TransactionInput
from src.services.results_service import ResultsService
from src.services.sales import ApplyTo, SaleService, StackChoice
from src.services.scan_into_opening import OpeningScanner, Place
from src.services.sealed.openings import Assignment, FinishOpening, IncompleteOpening, StateChanged
from src.services.sealed.products import FixedCard, ProductInput
from tests.ledger_helpers import card as any_card, check_results, correct_catalog, tx, world  # noqa: F401
from tests.test_ledger_api import api, dump, ok  # noqa: F401


def card(number, *args, **more):
    return any_card(number, *args, **{"first_edition": False, "condition": "Near Mint", **more})


@pytest.fixture
def scan(world, monkeypatch):  # noqa: F811
    """``scan(card, ref, **choice)`` saves into main.json."""
    world.store.save_collection(Collection(name="main", storage_definitions=[StorageDefinition(name="Box A")]), "main.json")
    world.scanner = OpeningScanner(world.operations, world.openings)
    monkeypatch.setattr(module, "opening_scanner", world.scanner)

    def one(which, ref, *, storage=None, ordinary=False, preferred=None, **choice):
        return world.scanner.record(Assignment(card=which, source_ref=ref, **choice), Place("main.json", storage), ordinary=ordinary,
                                    preferred_id=preferred)

    return one


def owned(world):  # noqa: F811
    """{(set code, storage): copies} of the collection."""
    out = {}
    for one in world.store.load_collection("main.json").cards:
        for variant in one.variants:
            for entry in variant.entries:
                key = (variant.set_code, entry.storage_location)
                out[key] = out.get(key, 0) + entry.quantity
    return out


def packs(world, opening):  # noqa: F811
    return {p.item.info["set_code"]: p.unit for p in world.view(opening).pulls}


def test_each_card_is_saved_at_once_with_its_own_undo(world, scan):  # noqa: F811
    opening = world.running_box()  # 3 packs of 4
    world.openings.scan_into(opening)
    saved = [scan(card(n), f"s{n}", storage="Box A") for n in (1, 2, 3, 4, 5)]
    assert [(s.result.status, s.result.pack) for s in saved] == [("assigned", 1)] * 4 + [("assigned", 2)]
    assert owned(world) == {(f"TDE-EN00{n}", "Box A"): 1 for n in (1, 2, 3, 4, 5)}
    assert world.view(opening).result.progress.units_unopened == 1
    # Undo in any order takes back exactly that card, in both places.
    world.operations.undo(saved[1].operation_id)
    assert ("TDE-EN002", "Box A") not in owned(world) and "TDE-EN002" not in packs(world, opening)
    # The gap in pack 1 is not filled by the next card: pack 2 is in progress.
    assert scan(card(6), "s6").result.pack == 2


def test_the_same_printing_twice_and_the_first_was_wrong(world, scan):  # noqa: F811
    opening = world.running_box()
    first, second = scan(card(1), "a"), scan(card(1), "b")
    assert owned(world) == {("TDE-EN001", None): 2} and second.result.twin_id == first.result.pull_id
    with pytest.raises(ConflictError, match="undo .* first") as refused:  # else the second could never be undone
        world.operations.undo(first.operation_id)
    assert refused.value.existing_id == second.operation_id
    world.scanner.take_out("a")  # works in any order
    assert owned(world) == {("TDE-EN001", None): 1}
    assert [p.source_ref for p in world.view(opening).pulls] == ["b"]


def test_a_retry_never_records_twice(world, scan):  # noqa: F811
    world.running_box()
    first = scan(card(1), "a")
    again = scan(card(2), "a")  # another device read it differently: still the same scan
    assert (again.operation_id, again.replayed, again.result.pull_id) == (first.operation_id, True, first.result.pull_id)
    found = []
    threads = [threading.Thread(target=lambda: found.append(scan(card(3), "both"))) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len({f.operation_id for f in found}) == 1 and sorted(f.replayed for f in found) == [False, True, True, True]
    assert owned(world) == {("TDE-EN001", None): 1, ("TDE-EN003", None): 1}


def test_after_an_undo_the_scan_is_asked_about(world, scan):  # noqa: F811
    opening = world.running_box()
    world.operations.undo(scan(card(1), "a").operation_id)
    asked = scan(card(1), "a")
    assert (asked.operation_id, asked.result.status, asked.result.suggestion.decision) == (None, "needs_choice", "choose")
    assert owned(world) == {}
    chosen = scan(card(1), "a", opening_id=opening)
    assert chosen.operation_id and not chosen.replayed and owned(world) == {("TDE-EN001", None): 1}


def test_what_does_not_clearly_fit_is_not_saved(world, scan):  # noqa: F811
    opening = world.running_box()
    other = scan(card(1, "XYZ"), "x")
    assert (other.operation_id, other.result.status) == (None, "ordinary")
    german = scan(card(1, region="DE"), "g", preferred=opening)
    assert (german.operation_id, german.result.status) == (None, "needs_choice")
    assert owned(world) == {} and not world.view(opening).pulls
    plain = scan(card(1, "XYZ"), "x", ordinary=True)
    assert plain.operation_id and owned(world) == {("XYZ-EN001", None): 1} and not world.view(opening).pulls
    assert scan(card(1, "XYZ"), "x", ordinary=True).replayed and scan(card(1, "XYZ"), "x").replayed
    world.operations.undo(plain.operation_id)
    assert owned(world) == {}


def test_unknown_language_or_edition_is_not_guessed(world, scan):  # noqa: F811
    world.running_box()
    with pytest.raises(ValueError, match="edition"):
        scan(card(1, first_edition=None), "a")
    with pytest.raises(ValueError, match="language"):
        scan(card(1).model_copy(update={"set_code": "TDE-001"}), "a")


def test_a_missing_storage_changes_nothing(world, scan):  # noqa: F811
    opening = world.running_box()
    with pytest.raises(ConflictError, match="Nowhere"):
        scan(card(1), "a", storage="Nowhere")
    assert owned(world) == {} and not world.view(opening).pulls and scan(card(1), "a").operation_id


def test_a_card_that_was_ordered_arrives_in_the_collection(world, scan):  # noqa: F811
    opening = world.running_box()
    lot = world.ledger.record(TransactionInput(type="buy", date="2026-12-06", counterparty="Test Shop", lines=[
        {"item": card(1).item(), "quantity": 2, "amount": "1.00", "expected": 2}])).result["id"] + ":1"
    saved = scan(card(1), "a", order_lot_id=lot)
    assert saved.result.status == "from_order" and owned(world) == {("TDE-EN001", None): 1}
    assert world.ledger.book().lots[lot].expected == 1 and not world.view(opening).pulls
    world.operations.undo(saved.operation_id)
    assert world.ledger.book().lots[lot].expected == 2 and owned(world) == {}


# --------------------------------------------------------------------------- cards to be decided


def test_an_unclear_card_keeps_its_place(world, scan):  # noqa: F811
    opening = world.running_box()
    world.openings.scan_into(opening)
    scan(card(1), "s1")
    scan(card(2), "s2")
    _, kept = world.openings.hold("unclear", reason="rarity")
    assert (kept.status, kept.pack) == ("held", 1)
    assert world.openings.hold("unclear")[1].pack == 1 and len(world.view(opening).holds) == 1  # a retry
    assert [scan(card(n), f"s{n}").result.pack for n in (3, 4)] == [1, 2]
    view = world.view(opening)
    assert view.result.progress.undecided == 1 and view.result.unrecorded_cards == 4  # 1 of pack 1, 3 of pack 2
    assert view.result.recorded_cost + view.result.unopened_cost == 1200
    decided = scan(card(9), "unclear")
    assert (decided.result.status, decided.result.pack) == ("assigned", 1) and not world.view(opening).holds
    assert owned(world)[("TDE-EN009", None)] == 1
    world.operations.undo(decided.operation_id)  # the question is back, with its place
    assert [h.unit for h in world.view(opening).holds] == [1] and ("TDE-EN009", None) not in owned(world)


def test_deciding_against_the_product(world, scan):  # noqa: F811
    opening = world.running_box()
    for ref in "abc":
        world.openings.hold(ref, opening_id=opening)
    foreign = scan(card(1, "XYZ"), "a")
    assert (foreign.operation_id, foreign.result.status, len(world.view(opening).holds)) == (None, "needs_choice", 3)
    assert scan(card(1, "XYZ"), "a", ordinary=True).operation_id and len(world.view(opening).holds) == 2
    assert scan(card(1, "XYZ"), "b", opening_id=opening).result.pack == 1  # the owner insists
    world.openings.drop_holds(["c", "never seen"])
    assert not world.view(opening).holds and world.openings.drop_holds(["c"]).operation_id is None


def test_no_place_without_a_product(world, scan):  # noqa: F811
    outcome, result = world.openings.hold("a")
    assert (outcome.operation_id, result.status) == (None, "needs_choice")
    first, second = world.running_box(), world.running_box(name="Second Box")
    assert world.openings.hold("a")[1].status == "needs_choice"  # none has a pack in progress
    scan(card(1), "s1", opening_id=second)
    assert world.openings.hold("a")[1].opening_id == second
    world.openings.hold("a", opening_id=first)
    assert [len(world.view(i).holds) for i in (first, second)] == [1, 0]


def test_an_opening_is_not_finished_unnoticed(world, scan):  # noqa: F811
    opening = world.running_box(packs=2, cards=2)
    for n in (1, 2, 3):
        scan(card(n), f"s{n}")
    world.openings.hold("open")
    with pytest.raises(IncompleteOpening) as refused:
        world.openings.finish(opening)
    assert (refused.value.packs, refused.value.cards, refused.value.undecided) == (0, 1, 1)
    done = world.openings.finish(opening, FinishOpening(accept_missing_cards=True))
    assert "to be decided" in done.warnings[0] and world.view(opening).result.unrecorded_cost == 300
    late = scan(card(4), "open")  # decided a week later: the cost is shared again
    assert late.result.pack == 2 and world.view(opening).result.unrecorded_cost == 0
    assert world.view(opening).result.recorded_cost == 1200


def test_a_kept_place_counts_when_packs_are_taken_out_or_closed(world, scan):  # noqa: F811
    opening = world.running_box(packs=2, cards=2)
    world.openings.hold("a", opening_id=opening)
    with pytest.raises(ConflictError):
        world.openings.take_packs(opening, 2)
    world.openings.take_packs(opening, 1)
    world.openings.set_pack(opening, 1)
    assert scan(card(1), "a").result.pack == 1  # the place is its own, although the pack is closed


def test_cancelling_an_opening_frees_the_places(world, scan):  # noqa: F811
    opening = world.running_box()
    world.openings.hold("a", opening_id=opening)
    cancelled = world.openings.cancel(opening)
    assert not [key for key in world.ledger.journal.records if key[0] == "hold"]
    world.ledger.undo(cancelled.operation_id)
    assert len(world.view(opening).holds) == 1


# --------------------------------------------------------------------------- corrections


def test_a_misread_card_is_corrected_in_both_places(world, scan):  # noqa: F811
    opening = world.running_box()
    saved = scan(card(1), "a", storage="Box A")
    _, operation, _ = world.scanner.correct("a", card(2, condition=None, first_edition=None))
    assert owned(world) == {("TDE-EN002", "Box A"): 1} and packs(world, opening) == {"TDE-EN002": 1}
    with pytest.raises(ConflictError):
        world.operations.undo(saved.operation_id)
    world.operations.undo(operation)
    assert owned(world) == {("TDE-EN001", "Box A"): 1} and packs(world, opening) == {"TDE-EN001": 1}
    world.operations.undo(saved.operation_id)
    assert owned(world) == {} and packs(world, opening) == {}


def test_a_card_scanned_twice_is_taken_out_wherever_it_is(world, scan):  # noqa: F811
    opening = world.running_box()
    scan(card(1), "a")
    scan(card(1), "b")
    world.openings.move(["b"], opening, pack=2)
    world.scanner.correct("b", card(5))
    collection = world.store.load_collection("main.json")  # the owner puts it into a box meanwhile
    next(c for c in collection.cards if c.card_id == 1005).variants[0].entries[0].storage_location = "Box A"
    world.store.save_collection(collection, "main.json")
    _, operation, _ = world.scanner.take_out("b")
    assert owned(world) == {("TDE-EN001", None): 1} and len(world.view(opening).pulls) == 1
    late = scan(card(1), "b")  # a late retry does not bring it back
    assert (late.operation_id, late.result.status) == (None, "needs_choice") and len(owned(world)) == 1
    world.operations.undo(operation)
    assert owned(world) == {("TDE-EN001", None): 1, ("TDE-EN005", "Box A"): 1}
    world.scanner.take_out("b")
    assert scan(card(1), "b", opening_id=opening).operation_id and owned(world) == {("TDE-EN001", None): 2}


@pytest.mark.parametrize("what", ["take_out", "correct"])
def test_a_scan_saved_again_between_looking_and_locking_is_looked_for_again(world, scan, monkeypatch, what):  # noqa: F811
    """Another device takes the scan out and saves it once more as another card; only that one may be changed."""
    opening = world.running_box()
    scan(card(1), "x")
    find, first = world.scanner._find, [True]

    def other():
        world.scanner.take_out("x")
        scan(card(2), "x", opening_id=opening)

    def found(name):
        out = find(name)
        if first:
            first.clear()
            thread = threading.Thread(target=other)
            thread.start()
            thread.join()
        return out

    monkeypatch.setattr(world.scanner, "_find", found)
    if what == "take_out":
        world.scanner.take_out("x")
        assert owned(world) == {} and packs(world, opening) == {}
    else:
        world.scanner.correct("x", card(3))
        assert owned(world) == {("TDE-EN003", None): 1} and list(packs(world, opening)) == ["TDE-EN003"]


def test_other_stores_follow_and_come_back(world, scan):  # noqa: F811
    world.running_box()
    seen = []
    world.operations.add_store("session", seen.append)
    place = Place("main.json", scanned_at="2026-12-22T05:00:00+00:00", follow=[{"store": "session", "data": {"saved": "a"}}],
                  undo_follow=[{"store": "session", "data": {"back": "a"}}])
    saved = world.scanner.record(Assignment(card=card(1), source_ref="a"), place)
    world.operations.undo(saved.operation_id)
    assert [(s.get("saved"), s.get("back"), s["undoes"]) for s in seen] == [("a", None, None), (None, "a", saved.operation_id)]


def test_a_box_over_http(world, scan, api):  # noqa: F811
    opening = world.running_box(packs=3, cards=2)
    ok(api("PUT", "/openings/scan-target", {"opening_id": opening}))
    body = {"collection": "main.json", "storage": "Box A"}
    first = ok(api("POST", "/openings/cards/scan", {**body, "card": dump(card(1)), "source_ref": "s1"}))
    assert first["saved"] and first["openings"][0]["packs"]["unopened"] == 2
    held = ok(api("POST", "/openings/cards/hold", {"source_ref": "s2", "reason": "rarity"}))
    assert held["result"]["status"] == "held" and held["openings"][0]["cards"]["undecided"] == 1
    third = ok(api("POST", "/openings/cards/scan", {**body, "card": dump(card(3)), "source_ref": "s3"}))
    assert third["result"]["pack"] == 2
    detail = ok(api("GET", f"/openings/{opening}"))
    assert [(u["source_ref"], u["pack"], u["reason"]) for u in detail["undecided"]] == [("s2", 1, "rarity")]
    fixed = ok(api("PATCH", f"/openings/cards/{third['result']['pull_id']}", {"card": dump(card(4))}))
    assert fixed["operation_id"].startswith("co-") and owned(world) == {("TDE-EN001", "Box A"): 1, ("TDE-EN004", "Box A"): 1}
    ok(api("POST", "/openings/cards/scan", {**body, "card": dump(card(2)), "source_ref": "s2"}))
    ok(api("POST", "/openings/cards/take-out", {"card": "s1"}))
    last = ok(api("GET", "/undo?scope=collection:main.json"))["operations"][0]
    assert last["affects"] == ["collection", "ledger"]
    ok(api("POST", "/undo", {"operation_id": last["id"]}))
    assert owned(world)[("TDE-EN001", "Box A")] == 1
    ok(api("POST", "/openings/cards/hold", {"source_ref": "s5"}))
    ok(api("POST", "/openings/cards/drop", {"source_refs": ["s5"]}))
    refused = ok(api("POST", "/openings/cards/scan", {**body, "card": dump(card(1, "XYZ")), "source_ref": "s6"}))
    assert not refused["saved"] and refused["result"]["suggestion"]["decision"] == "choose"
    gone = {"collection": "gone.json", "card": dump(card(8)), "source_ref": "s8"}
    assert api("POST", "/openings/cards/scan", gone).status_code == 409
    check_results(world, ResultsService(world.ledger, world.store))


@pytest.mark.parametrize("seed", range(8))
def test_collection_and_boxes_agree_whatever_happens(world, scan, seed):  # noqa: F811
    """Random scans, retries, waiting cards, corrections and undo: each saved scan is one copy, in both places."""
    rng, boxes = random.Random(seed), [world.running_box(packs=4, cards=3), world.running_box(name="Second", packs=4, cards=3)]
    inside, refused, codes = {}, 0, {f"TDE-EN{n:03d}": n for n in range(1, 7)}  # ref: number of the card saved for it
    results = ResultsService(world.ledger, world.store)

    def ref():
        return f"s{rng.randrange(25)}"

    def save():
        which, number = ref(), rng.randrange(1, 7)
        choice = rng.choice([{}, {"opening_id": rng.choice(boxes)}, {"ordinary": True}])
        saved = scan(card(number), which, storage=rng.choice([None, "Box A"]), **choice)
        if saved.operation_id and not saved.replayed:
            assert which not in inside
            inside[which] = number
        elif saved.replayed:
            assert which in inside

    def wait():
        which = ref()
        world.openings.hold(which, opening_id=rng.choice([None, *boxes])) if which not in inside else None

    def correct():
        which, number = ref(), rng.randrange(1, 7)
        world.scanner.correct(which, card(number))
        inside[which] = number

    def take_out():
        which = ref()
        world.scanner.take_out(which)
        del inside[which]

    def move():
        world.openings.move([ref()], rng.choice(boxes))

    def undo():
        rows = [r for r in world.operations.list(limit=1000) if not r["undone"] and not r["undoes"]]
        if rows:
            record = rng.choice(rows[:6])
            world.operations.undo(record["id"])
            which = record["result"]["source_ref"]
            inside.pop(which, None)
            earlier = next((r for r in world.operations.list(limit=1000) if not r["undone"] and not r["undoes"]
                            and r["result"]["source_ref"] == which), None)
            if earlier is not None and earlier["name"] != module.TAKEN_OUT:
                inside[which] = codes[earlier["result"]["copy"]["variant_id"].replace("vTDE", "TDE-EN").rstrip("C").replace(
                    "TDE-EN", "TDE-EN00")]

    for _ in range(120):
        before = (owned(world), world.ledger.book())
        try:
            rng.choice([save, save, save, save, wait, wait, correct, take_out, move, undo, undo])()
        except (ConflictError, NotFoundError, LedgerError):
            refused += 1
            assert (owned(world), world.ledger.book()) == before
        copies = {}
        for number in inside.values():
            code = f"TDE-EN{number:03d}"
            copies[code] = copies.get(code, 0) + 1
        have = {}
        for (code, _), count in owned(world).items():
            have[code] = have.get(code, 0) + count
        assert have == copies
        pulls = {p.source_ref: codes[p.item.info["set_code"]] for box in boxes for p in world.view(box).pulls}
        assert all(inside[which] == number for which, number in pulls.items())
        assert not {h.source_ref for box in boxes for h in world.view(box).holds} & set(pulls)
        assert world.ledger.book().balance()["difference"] == 0
    assert len(inside) > 5 and refused > 5
    check_results(world, results)


def test_a_scan_does_not_wait_and_lie_in_a_pack(world, scan):  # noqa: F811
    opening = world.running_box()
    scan(card(1), "a")
    operation = world.scanner.take_out("a", request_id="t")[1]
    assert world.scanner.take_out("a", request_id="t")[1:] == (operation, True)  # the same request again
    world.openings.hold("a", opening_id=opening)
    with pytest.raises(LedgerError, match="waits for a decision"):
        world.operations.undo(operation)
    world.openings.drop_holds(["a"])
    world.operations.undo(operation)
    assert owned(world) == {("TDE-EN001", None): 1} and len(world.view(opening).pulls) == 1


def test_an_ordinary_card_that_came_back_does_not_wait_any_more(world, scan):  # noqa: F811
    opening = world.running_box()
    scan(card(1), "a", ordinary=True)
    operation = world.scanner.take_out("a")[1]
    world.openings.hold("a", opening_id=opening)
    world.operations.undo(operation)
    assert scan(card(1), "a").replayed and not world.view(opening).holds


def test_a_late_retry_does_not_bring_an_ordinary_card_back(world, scan):  # noqa: F811
    world.running_box()
    scan(card(1), "a", ordinary=True)
    world.scanner.take_out("a")
    late = scan(card(1), "a")  # it would fit the open box
    assert (late.operation_id, late.result.status) == (None, "needs_choice") and owned(world) == {}


def test_an_old_removal_is_not_undone_after_the_card_was_scanned_again(world, scan):  # noqa: F811
    world.running_box()
    scan(card(1), "a", ordinary=True)
    removal = world.scanner.take_out("a")[1]
    again = scan(card(2), "a", ordinary=True)  # another printing, so no stack in common
    with pytest.raises(ConflictError, match="undo .* first") as refused:
        world.operations.undo(removal)
    assert refused.value.existing_id == again.operation_id and owned(world) == {("TDE-EN002", None): 1}


def test_a_waiting_card_stops_finishing_also_if_nothing_else_is_missing(world, scan):  # noqa: F811
    product = world.product(packs=1, cards=None)
    world.stock(product)
    opening = world.start(product, allow_unknown=True)
    scan(card(1), "b", opening_id=opening)
    world.openings.hold("a", opening_id=opening)
    all_there = {"missing_cards": 0, "accept_unknown_split": True}  # "no card of a pack is missing"
    with pytest.raises(IncompleteOpening) as refused:
        world.openings.finish(opening, FinishOpening(**all_there))
    assert (refused.value.cards, refused.value.undecided) == (0, 1)
    world.openings.drop_holds(["a"])
    world.openings.finish(opening, FinishOpening(**all_there))


# --------------------------------------------------------------------------- only the scanned copy, never another one


def _old_copy(world, number, storage="Binder"):  # noqa: F811
    """A copy the owner had long before the scan."""
    one = card(number)

    def add(collection):
        collection.storage_definitions.append(StorageDefinition(name=storage))
        collection.cards.append(CollectionCard(card_id=one.card_id, name=one.name, variants=[CollectionVariant(
            variant_id=one.variant_id, set_code=one.set_code, rarity=one.rarity, entries=[
                CollectionEntry(quantity=1, condition="Near Mint", language="EN", first_edition=False, storage_location=storage)])]))
        return True

    world.store.update_collection("main.json", add)


def _place(world, number, change):  # noqa: F811
    """``change(entries)`` of one card, as the owner does it on the card page."""
    def edit(collection):
        [variant] = [v for c in collection.cards if c.card_id == 1000 + number for v in c.variants]
        change(variant.entries)
        return True

    world.store.update_collection("main.json", edit)


def _sell(world, number, storage):  # noqa: F811
    return SaleService(world.operations).record(
        tx("sell", {"item": card(number).item(), "quantity": 1, "amount": "9.00"}, date="2026-12-20"),
        ApplyTo(collection="main.json", entries=[StackChoice(line=0, quantity=1, condition="Near Mint", language="EN",
                                                             first_edition=False, storage=storage)]))


def test_taking_out_a_sold_scan_leaves_the_old_copy(world, scan):  # noqa: F811
    _old_copy(world, 3)
    opening = world.running_box()
    scan(card(3), "a", storage="Box A")
    sale = _sell(world, 3, "Box A")
    result, operation, _ = world.scanner.take_out("a")
    assert owned(world) == {("TDE-EN003", "Binder"): 1} and not world.view(opening).pulls
    assert "sold or given away" in result["warnings"][0]
    world.operations.undo(operation)
    world.operations.undo(sale.operation_id)  # the copy is back where the scan had put it
    assert "warnings" not in world.scanner.take_out("a")[0] and owned(world) == {("TDE-EN003", "Binder"): 1}


def test_correcting_a_sold_scan_leaves_the_old_copy(world, scan):  # noqa: F811
    _old_copy(world, 3)
    opening = world.running_box()
    scan(card(3), "a", storage="Box A")
    _sell(world, 3, "Box A")
    result = world.scanner.correct("a", card(2))[0]
    assert owned(world) == {("TDE-EN003", "Binder"): 1} and packs(world, opening) == {"TDE-EN002": 1} and result["warnings"]
    [sold] = [m for m in world.ledger.book().movements if m.type == "sell"]
    assert sold.item.info["card_id"] == 1002 and sold.cost is not None
    world.scanner.correct("a", card(4))  # and once more
    assert owned(world) == {("TDE-EN003", "Binder"): 1}


def test_a_scan_removed_by_hand_is_not_replaced_by_the_old_copy(world, scan, api):  # noqa: F811
    _old_copy(world, 3)
    opening = world.running_box()
    for ref in "ab":
        scan(card(3), ref, storage="Box A")
    _place(world, 3, lambda entries: entries.pop())  # both scans leave, the old copy stays
    fixed = ok(api("PATCH", f"/openings/cards/{world.view(opening).pulls[0].id}", {"card": dump(card(5))}))
    gone = ok(api("POST", "/openings/cards/take-out", {"card": "b"}))
    for answer in (fixed, gone):
        assert "collection stays as it is" in answer["warnings"][0]
    assert owned(world) == {("TDE-EN003", "Binder"): 1} and packs(world, opening) == {"TDE-EN005": 1}
    # Another copy that comes to the old place later is not the scanned one either.
    _place(world, 3, lambda entries: entries.append(entries[0].model_copy(update={"storage_location": "Box A"})))
    world.scanner.take_out("a")
    assert owned(world) == {("TDE-EN003", "Binder"): 1, ("TDE-EN003", "Box A"): 1}


@pytest.mark.parametrize("days", [1, 35])
@pytest.mark.parametrize("action", ["take out", "correct", "follow a move"])
def test_a_scan_never_takes_a_replacement_after_the_clock_goes_back(world, scan, monkeypatch, days, action):  # noqa: F811
    _old_copy(world, 3)
    world.running_box()
    stamp = datetime(2030, 5, 15, tzinfo=timezone.utc)
    monkeypatch.setattr(history, "_utc_now", lambda: stamp)
    monkeypatch.setattr(operations, "_now", lambda: stamp.isoformat(timespec="milliseconds").replace("+00:00", "Z"))
    scan(card(3), "a", storage="Box A")
    stamp -= timedelta(days=days)
    if action == "follow a move":
        _place(world, 3, lambda entries: setattr(entries[-1], "storage_location", "Drawer"))
    else:
        _place(world, 3, lambda entries: entries.pop())
    _place(world, 3, lambda entries: entries.append(entries[0].model_copy(update={"storage_location": "Box A"})))
    result = world.scanner.correct("a", card(5))[0] if action == "correct" else world.scanner.take_out("a")[0]
    assert owned(world) == {("TDE-EN003", "Binder"): 1, ("TDE-EN003", "Box A"): 1}
    assert bool(result.get("warnings")) == (action != "follow a move")


def test_a_scan_after_clock_rollback_ignores_the_previous_removal(world, scan, monkeypatch):  # noqa: F811
    _old_copy(world, 3)
    world.running_box()
    stamp = datetime(2030, 5, 15, tzinfo=timezone.utc)
    monkeypatch.setattr(history, "_utc_now", lambda: stamp)
    monkeypatch.setattr(operations, "_now", lambda: stamp.isoformat(timespec="milliseconds").replace("+00:00", "Z"))
    _place(world, 3, lambda entries: entries.append(entries[0].model_copy(update={"storage_location": "Box A"})))
    _place(world, 3, lambda entries: entries.pop())
    stamp -= timedelta(days=35)
    scan(card(3), "a", storage="Box A")
    assert "warnings" not in world.scanner.take_out("a")[0]
    assert owned(world) == {("TDE-EN003", "Binder"): 1}


def test_a_scan_is_followed_through_recorded_moves_only(world, scan):  # noqa: F811
    def put(storage, *, back=False):
        return lambda entries: setattr(entries[0 if back else -1], "storage_location", storage)

    _old_copy(world, 3)
    world.running_box()
    scan(card(3), "a")
    _place(world, 3, put("Box A"))
    _place(world, 3, put("Elsewhere"))
    _place(world, 3, put("Drawer", back=True))  # the old copy moves too
    world.scanner.take_out("a")
    assert owned(world) == {("TDE-EN003", "Drawer"): 1}
    # Two copies leave for two places: nobody can say which one is which.
    scan(card(4), "b")
    scan(card(4), "c")

    def split(entries):
        entries[0].quantity, entries[0].storage_location = 1, "Box A"
        entries.append(entries[0].model_copy(update={"storage_location": "Drawer"}))

    _place(world, 4, split)
    assert world.scanner.take_out("b")[0]["warnings"] and owned(world)[("TDE-EN004", "Box A")] == owned(world)[("TDE-EN004", "Drawer")] == 1


def test_a_large_change_in_between_is_followed_too(world, scan):  # noqa: F811
    world.running_box()
    many = [card(n) for n in range(100, 1400)]

    def fill(collection):
        collection.cards.extend(CollectionCard(card_id=one.card_id, name=one.name, variants=[CollectionVariant(
            variant_id=one.variant_id, set_code=one.set_code, rarity=one.rarity, entries=[CollectionEntry(quantity=1)])]) for one in many)
        return True

    world.store.update_collection("main.json", fill)
    scan(card(9999), "a", storage="Box A")  # sorted last, so the history lists it only in its full record

    def everything(collection):
        for one in collection.cards:
            one.variants[0].entries[0].storage_location = "Attic"
        return True

    world.store.update_collection("main.json", everything)
    assert "warnings" not in world.scanner.take_out("a")[0]
    assert ("TDE-EN9999", "Attic") not in owned(world) and len(owned(world)) == len(many)


def test_an_ordinary_card_that_is_gone_is_not_taken_from_elsewhere(world, scan):  # noqa: F811
    _old_copy(world, 3)
    scan(card(3), "a", storage="Box A", ordinary=True)
    _place(world, 3, lambda entries: entries.pop())
    for change in (lambda: world.scanner.take_out("a"), lambda: world.scanner.correct("a", card(2))):
        with pytest.raises(ConflictError, match="Nothing was changed"):
            change()
    assert owned(world) == {("TDE-EN003", "Binder"): 1}


def test_a_wrong_file_name_is_refused(world, scan, api):  # noqa: F811
    body = {"collection": "../main.json", "card": dump(card(1)), "source_ref": "a"}
    assert api("POST", "/openings/cards/scan", body).status_code == 422


@pytest.mark.parametrize("change", ["take out", "correct"])
def test_a_copy_that_left_a_mixed_stack_makes_the_place_unknown(world, scan, change):  # noqa: F811
    def act(ref):
        return (world.scanner.take_out(ref) if change == "take out" else world.scanner.correct(ref, card(9)))[0]

    _old_copy(world, 3, storage="Box A")
    opening = world.running_box()
    scan(card(3), "a", storage="Box A")
    _place(world, 3, lambda entries: setattr(entries[0], "quantity", 1))  # one of the two leaves, nobody says which
    assert "not clear any more" in act("a")["warnings"][0]
    assert owned(world) == {("TDE-EN003", "Box A"): 1}
    # Moved next to an old copy, then one of the two moves on.
    _old_copy(world, 4)
    scan(card(4), "b", storage="Box A")

    def together(entries):
        entries[0].quantity = 2
        entries.pop()

    def one_moves(entries):
        entries[0].quantity = 1
        entries.append(entries[0].model_copy(update={"storage_location": "Shelf"}))

    _place(world, 4, together)
    _place(world, 4, one_moves)
    assert "not clear any more" in act("b")["warnings"][0]
    assert {key: n for key, n in owned(world).items() if key[0] == "TDE-EN004"} == {("TDE-EN004", "Binder"): 1, ("TDE-EN004", "Shelf"): 1}
    assert packs(world, opening) == ({} if change == "take out" else {"TDE-EN009": 1})


def test_copies_added_to_the_stack_are_harmless(world, scan):  # noqa: F811
    world.running_box()
    scan(card(3), "a", storage="Box A")
    _place(world, 3, lambda entries: setattr(entries[0], "quantity", 3))
    assert "warnings" not in world.scanner.take_out("a")[0] and owned(world) == {("TDE-EN003", "Box A"): 2}


@pytest.mark.parametrize("state", ["corrected", "corrected, undone", "moved, corrected, moved", "moved, corrected, undone, moved"])
def test_a_scan_is_found_after_the_catalog_was_corrected(world, scan, state):  # noqa: F811
    opening = world.running_box()
    scan(card(1), "s1", storage="Box A")
    scan(card(2), "s2", storage="Box A")
    done, place = None, "Box A"
    for number, step in enumerate(state.split(", ")):
        if step == "moved":
            place = f"Place {number}"
            _place(world, 1, lambda entries: setattr(entries[0], "storage_location", place))
        elif step == "corrected":
            done = correct_catalog(world, card(1), "TDE-DE001")
        else:
            world.operations.undo(done)
    if done and state.endswith("corrected"):
        assert packs(world, opening) == {"TDE-DE001": 1, "TDE-EN002": 1}
    result, _, _ = world.scanner.take_out("s1")
    assert not result.get("warnings") and owned(world) == {("TDE-EN002", "Box A"): 1} and packs(world, opening) == {"TDE-EN002": 1}


def test_a_card_that_two_devices_send_is_saved_once(world, scan):  # noqa: F811
    opening = world.running_box()
    world.openings.scan_into(opening)
    saved = []
    for key_id in ("phone", "tablet"):
        with acting_as(Actor(kind="api_key", name=key_id, key_id=key_id)):
            saved.append(scan(card(1), "same", storage="Box A"))
    assert saved[0].operation_id == saved[1].operation_id and saved[1].replayed
    assert owned(world) == {("TDE-EN001", "Box A"): 1}


# ------------------------------------------------------------------------------ cards that are ticked off

INTO = {"condition": "Good", "language": "EN", "first_edition": True}


def deck(world, language=None):  # noqa: F811
    """1 x card 1 and 3 x card 2 lie in every copy."""
    fixed = [FixedCard(item=any_card(1, "TSD").item(), quantity=1), FixedCard(item=any_card(2, "TSD").item(), quantity=3)]
    product = world.products.create(ProductInput(name="Test Deck", type="structure_deck", set_codes=["TSD"], fixed_cards=fixed)).result["id"]
    world.stock(product, 1, "10.00", language=language or "EN")
    return world.start(product)


def test_ticked_cards_go_into_the_collection_as_one_operation(world, scan):  # noqa: F811
    opening = deck(world)
    done = world.scanner.tick(opening, None, Place("main.json", "Box A"), **INTO, request_id="k")
    assert owned(world) == {("TSD-EN001", "Box A"): 1, ("TSD-EN002", "Box A"): 3} and len(world.view(opening).pulls) == 4
    assert world.view(opening).result.progress.complete
    again = world.scanner.tick(opening, None, Place("main.json", "Box A"), **INTO, request_id="k")  # the answer got lost
    assert again.replayed and sum(owned(world).values()) == 4
    with pytest.raises(StateChanged, match="recorded already"):
        world.scanner.tick(opening, None, Place("main.json"), **INTO)
    [entry] = [e for card_ in world.store.load_collection("main.json").cards if card_.card_id == 1001 for v in card_.variants for e in v.entries]
    assert (entry.condition, entry.language, entry.first_edition) == ("Good", "EN", True)
    world.operations.undo(done.operation_id)
    assert not owned(world) and not world.view(opening).pulls
    check_results(world, ResultsService(world.ledger, world.store))


def test_a_card_that_was_scanned_is_not_ticked_off_again(world, scan):  # noqa: F811
    opening = deck(world)
    scan(card(2, "TSD"), "s", opening_id=opening, pack=0)
    world.scanner.tick(opening, None, Place("main.json"), **INTO)
    assert owned(world) == {("TSD-EN001", None): 1, ("TSD-EN002", None): 3}


def test_a_ticked_card_is_corrected_and_removed_like_a_scanned_one(world, scan):  # noqa: F811
    opening = deck(world)
    world.scanner.tick(opening, {"1": 2}, Place("main.json"), **INTO)
    first, second = (p.source_ref for p in world.view(opening).pulls)
    world.scanner.correct(first, any_card(3, "TSD"))
    assert owned(world) == {("TSD-EN002", None): 1, ("TSD-EN003", None): 1}
    changed = next(p for p in world.view(opening).pulls if p.source_ref == first)
    assert changed.item.facets == {"condition": "Good", "edition": "1st", "language": "EN"}  # nobody said anything else
    gone = world.scanner.take_out(second)
    assert owned(world) == {("TSD-EN003", None): 1} and len(world.view(opening).pulls) == 1
    world.operations.undo(gone[1])
    assert sum(owned(world).values()) == 2


def test_another_language_changes_the_set_code(world, scan):  # noqa: F811
    opening = deck(world)
    world.scanner.tick(opening, {"0": 1}, Place("main.json"), condition="Mint", language="DE", first_edition=False)
    assert owned(world) == {("TSD-DE001", None): 1}


def test_the_api_ticks_into_a_collection_or_only_in_the_books(world, scan, api):  # noqa: F811
    opening = deck(world)
    ok(api("POST", f"/openings/{opening}/contents", {"slots": {"0": 1}}))
    assert not owned(world)
    done = ok(api("POST", f"/openings/{opening}/contents", {"into": {"collection": "main.json", "language": "en"}}, key="k"))
    assert owned(world) == {("TSD-EN002", None): 3} and done["opening"]["cards"]["recorded"] == 4
    assert api("POST", f"/openings/{opening}/contents", {"into": {"collection": "main.json"}}).json()["code"] == "state_changed"
    ok(api("POST", "/undo", {"operation_id": done["operation_id"]}))
    assert not owned(world) and len(world.view(opening).pulls) == 1


def test_the_language_of_the_opened_product_counts_if_none_is_said(world, scan):  # noqa: F811
    opening = deck(world, "DE")
    world.scanner.tick(opening, {"0": 1}, Place("main.json"), condition="Mint", language=None, first_edition=False)
    assert owned(world) == {("TSD-DE001", None): 1}


def test_asian_english_stays_the_printing_it_is(world, scan):  # noqa: F811
    product = world.products.create(ProductInput(name="Test Deck", type="structure_deck", set_codes=["TSD"], fixed_cards=[
        FixedCard(item=any_card(1, "TSD", "AE").item(), quantity=1)])).result["id"]
    world.stock(product, 1, "10.00")
    opening = world.start(product)
    world.scanner.tick(opening, None, Place("main.json"), **INTO)
    assert owned(world) == {("TSD-AE001", None): 1}


def test_ticked_cards_are_undone_with_what_was_done_to_them_first(world, scan):  # noqa: F811
    opening = deck(world)
    done = world.scanner.tick(opening, None, Place("main.json"), **INTO)
    gone = world.scanner.take_out(world.view(opening).pulls[0].source_ref)
    with pytest.raises(ConflictError):
        world.operations.undo(done.operation_id)
    assert sum(owned(world).values()) == len(world.view(opening).pulls) == 3
    world.operations.undo(gone[1])
    world.operations.undo(done.operation_id)
    assert not owned(world) and not world.view(opening).pulls


def test_a_storage_that_is_not_there_changes_nothing(world, scan):  # noqa: F811
    opening = deck(world)
    with pytest.raises(ConflictError, match="no storage"):
        world.scanner.tick(opening, None, Place("main.json", "Nowhere"), **INTO)
    assert not owned(world) and not world.view(opening).pulls


def test_two_devices_tick_the_same_cards_once(world, scan):  # noqa: F811
    opening, results = deck(world), []

    def press():
        try:
            results.append(world.scanner.tick(opening, None, Place("main.json"), **INTO))
        except StateChanged as refused:
            results.append(refused)

    threads = [threading.Thread(target=press) for _ in range(4)]
    [t.start() for t in threads], [t.join() for t in threads]
    assert sum(isinstance(one, StateChanged) for one in results) == 3 and sum(owned(world).values()) == 4


def test_a_full_disk_at_the_note_of_the_chosen_product_refuses_nothing(world, scan, monkeypatch):  # noqa: F811
    """It is only written if the last card is more than 5 minutes ago."""
    opening, target, tried = world.running_box(), world.openings.target, []
    world.openings.scan_into(opening)

    def full(chosen):
        tried.append(chosen)
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(target, "set", full)
    monkeypatch.setattr(target, "_read", lambda: {"opening_id": opening, "used_at": time.time() - 301})
    assert scan(card(1), "a").operation_id and owned(world) == {("TDE-EN001", None): 1}
    outcome, [row] = world.openings.assign([Assignment(card=card(2), source_ref="b", opening_id=opening)])
    assert outcome.operation_id and row.status == "assigned"
    assert world.openings.hold("c")[0].operation_id
    assert tried == [opening] * 3
    with pytest.raises(OSError):  # a choice of the owner that is not saved is said
        world.openings.scan_into(opening)


def test_a_correction_keeps_what_the_copy_is_now(world, scan):  # noqa: F811
    opening = world.running_box()
    scan(card(1), "a")
    collection = world.store.load_collection("main.json")
    collection.cards[0].variants[0].entries[0].condition = "Played"  # changed on the page of the card
    world.store.save_collection(collection, "main.json")
    world.scanner.correct("a", any_card(2))
    [entry] = [e for c in world.store.load_collection("main.json").cards for v in c.variants for e in v.entries]
    assert (entry.condition, entry.first_edition) == ("Played", False)
    assert world.view(opening).pulls[0].item.facets["condition"] == "Played"


def _entries(world):  # noqa: F811
    return [(v.set_code, e.condition, e.language, e.first_edition, e.storage_location, e.storage_position)
            for c in world.store.load_collection("main.json").cards for v in c.variants for e in v.entries]


GERMAN = dict(region="DE", condition="Played", first_edition=True)


@pytest.mark.parametrize("how", ["scanned", "ticked"])
def test_a_german_copy_stays_german_when_its_printing_is_corrected(world, scan, how):  # noqa: F811
    """L2-01: the window names the printing as the catalog does, with its English code."""
    if how == "scanned":
        opening = world.running_box()
        scan(card(1, **GERMAN), "a", storage="Box A", opening_id=opening)
    else:
        opening = deck(world)
        world.scanner.tick(opening, {"0": 1}, Place("main.json", "Box A"), condition="Played", language="DE", first_edition=True)
    collection = world.store.load_collection("main.json")
    collection.cards[0].variants[0].entries[0].storage_position = "P1-S2"
    world.store.save_collection(collection, "main.json")
    before, [pull] = _entries(world), world.view(opening).pulls
    english = any_card(2, "TDE" if how == "scanned" else "TSD")
    _, operation, _ = world.scanner.correct(pull.id, english)
    code = english.set_code.replace("-EN", "-DE")
    assert _entries(world) == [(code, "Played", "DE", True, "Box A", "P1-S2")]
    [now] = world.view(opening).pulls
    assert now.item.info["set_code"] == code and now.item.facets == {"condition": "Played", "edition": "1st", "language": "DE"}
    world.operations.undo(operation)
    assert _entries(world) == before and world.view(opening).pulls[0].item == pull.item

    world.scanner.correct(pull.id, any_card(2, "TDE" if how == "scanned" else "TSD", language="EN"))  # said, so it counts
    assert _entries(world) == [(english.set_code, "Played", "EN", True, "Box A", "P1-S2")]


def test_a_correction_asks_for_the_language_if_the_printing_is_only_english(world, scan):  # noqa: F811
    opening = world.running_box()
    scan(card(1, **GERMAN), "a", opening_id=opening)
    before, old = _entries(world), any_card(2).model_copy(update={"set_code": "TDE-002"})
    with pytest.raises(ValueError, match="say the language"):
        world.scanner.correct("a", old)
    assert _entries(world) == before
    world.scanner.correct("a", old.model_copy(update={"language": "EN"}))
    assert _entries(world)[0][:3] == ("TDE-002", "Played", "EN")


def test_the_language_said_in_a_correction_counts_before_the_code(world, scan):  # noqa: F811
    opening = world.running_box()
    scan(card(1), "a", opening_id=opening)
    world.scanner.correct("a", any_card(2, language="DE"))
    assert _entries(world)[0][:3] == ("TDE-DE002", "Near Mint", "DE")


def test_a_german_card_that_is_only_in_the_books_stays_german(world, scan, api):  # noqa: F811
    opening = world.running_box()
    world.assign(card(1, **GERMAN), opening_id=opening)
    [pull] = world.view(opening).pulls
    ok(api("PATCH", f"/openings/cards/{pull.id}", {"card": {"card_id": 1002, "variant_id": "vTDE2C", "set_code": "TDE-EN002", "rarity": "Common"}}))
    [now] = world.view(opening).pulls
    assert now.item.info["set_code"] == "TDE-DE002" and now.item.facets == pull.item.facets
    refused = api("PATCH", f"/openings/cards/{pull.id}", {"card": {"card_id": 1002, "variant_id": "x", "set_code": "TDE-002", "rarity": "Common"}})
    assert refused.status_code == 422 and "say the language" in refused.text


@pytest.mark.parametrize("later", [True, False], ids=["a second spelling came later", "alone"])
def test_a_scanned_copy_is_taken_out_of_the_stack_it_went_onto(world, scan, later):  # noqa: F811
    opening = world.running_box()
    collection = world.store.load_collection("main.json")
    old = CollectionEntry(quantity=2, language="en", purchase_price=1.0, purchase_date="2025-01-01")
    collection.cards = [CollectionCard(card_id=card(1).card_id, name=card(1).name, variants=[CollectionVariant(
        variant_id=card(1).variant_id, set_code=card(1).set_code, rarity=card(1).rarity, entries=[old])])]
    world.store.save_collection(collection, "main.json")

    def stacks():
        return sorted((e.language, e.quantity, e.purchase_date) for c in world.store.load_collection("main.json").cards for v in c.variants for e in v.entries)

    scan(card(1), "a")
    assert [one[:2] for one in stacks()] == [("en", 3)]  # no second stack
    if later:
        collection = world.store.load_collection("main.json")
        entries = collection.cards[0].variants[0].entries
        entries.insert(0, CollectionEntry(quantity=1, language="EN", purchase_price=5.0, purchase_date="2026-01-01"))
        world.store.save_collection(collection, "main.json")
    before = stacks()
    _, operation, _ = world.scanner.take_out("a")
    assert [one[:2] for one in stacks()] == ([("EN", 1), ("en", 2)] if later else [("en", 2)]) and world.view(opening)
    world.operations.undo(operation)
    assert stacks() == before
