"""What a seller wrote changes the order, the collection and the money together. Every order here is invented."""

import os
from types import SimpleNamespace

import pytest

from src.core.models import Collection
from src.api import common
from src.services.changed_orders import OrderChanges
from src.services import printing_ids
from src.services.ledger.service import ORDER_CHANGES
from src.services.sealed.yugioh import CardInput
from tests.ledger_helpers import world  # noqa: F401
from tests.test_import_drafts import CARDS, api, imports, read  # noqa: F401
from tests.test_ledger_api import ok
from tests.test_mcp_evening import evening  # noqa: F401
from tests.test_old_orders import move, service  # noqa: F401

ORDER = """Order #9200002
Seller: Kartenhaus Nord
Paid on: 03.11.2026
Yugioh Singles:
2 Test Dragon 001 EN NM TDE UR First Edition 3,20 EUR
2 Lonely Knight 004 EN EX TLK R 1,05 EUR
Article Value: 8,50 EUR
Shipping: 1,25 EUR
Total: 9,75 EUR
"""
DAY = "2026-11-10"


@pytest.fixture
def order(service, imports, monkeypatch):  # noqa: F811
    """An order that arrived, in a collection of its own."""
    monkeypatch.setattr(common, "persistence_manager", lambda: imports.store)
    return save(imports, read(imports, ORDER, record_purchase=True, collection="main.json", default_storage="New"))


def save(service, view):  # noqa: F811
    return service.commit(view.draft.id, revision=view.draft.revision, base=view.plan.base)[1].result["transaction_id"]


def stacks(imports):  # noqa: F811
    """{(set code, language, condition, first edition, storage): (copies, price)}"""
    return {(v.set_code, e.language, e.condition, e.first_edition, e.storage_location): (e.quantity, e.purchase_price)
            for c in imports.store.load_collection("main.json").cards for v in c.variants for e in v.entries}


def look(api, *changes, answers=None, status=200, **order):  # noqa: F811
    done = api("POST", "/money/orders/change", {"order": order or {"number": "9200002"}, "changes": [{"date": DAY, **one} for one in changes], "answers": answers or {}})
    assert done.status_code == status, done.text
    return done.json()["preview"] if status == 200 else done.json()


def change(api, *changes, answers=None, **order):  # noqa: F811
    body = {"order": order or {"number": "9200002"}, "changes": [{"date": DAY, **one} for one in changes], "answers": answers or {}}
    preview = ok(api("POST", "/money/orders/change", body))["preview"]
    assert preview["token"], preview["questions"]
    return preview, ok(api("POST", "/money/orders/change", {**body, "token": preview["token"]}))["result"]


def detail(api, order):  # noqa: F811
    return ok(api("GET", f"/money/entries/{order}", scope="read"))


DRAGON, KNIGHT = ("TDE-EN001", "EN", "Near Mint", True, "New"), ("TLK-EN004", "EN", "Excellent", False, "New")


def test_everything_a_seller_can_write_is_one_step(imports, order, api):  # noqa: F811
    before, files = stacks(imports), open(os.path.join(imports.store.data_dir, "main.json")).read()
    assert (before[DRAGON], before[KNIGHT]) == ((2, 3.2), (2, 1.05))
    preview, done = change(
        api, {"do": "change", "line": "Test Dragon", "quantity": 1, "to": {"language": "German"}, "note": "German instead of English"},
        {"do": "remove", "line": "TLK-EN004", "quantity": 1, "refund": "1.05"},
        {"do": "replace", "line": "Lonely Knight", "to": {"name": "Test Mage", "code": "TDE-EN002", "rarity": "Ultra Rare"}},
        {"do": "tip", "amount": "1.00"})
    assert (preview["original_total"], preview["total_before"], preview["total"], preview["refunded"], preview["paid"]) == ("9.75", "9.75", "10.75", "1.05", "9.70")
    assert [len(step["words"]) > 0 for step in preview["steps"]] == [True] * 4
    now = stacks(imports)
    assert now[DRAGON] == (1, 3.2) and now["TDE-DE001", "DE", "Near Mint", True, "New"] == (1, 3.2)
    assert KNIGHT not in now and now["TDE-EN002", "EN", "Excellent", False, "New"] == (1, 1.05)
    entry = detail(api, order)
    assert (entry["original_total"], entry["total"], entry["refunded"]) == ("9.75", "10.75", "1.05")
    [old, german, knight, mage] = entry["line_list"]
    assert (old["quantity"], german["quantity"], knight["quantity"], mage["quantity"]) == (1, 1, 1, 1)
    assert german["changes"][0]["was"]["facets"]["language"] == "EN" and german["changes"][0]["note"] == "German instead of English"
    assert knight["never_came"] == 1 and knight["gone"][0] | {"entry_id": ""} == {
        "entry_id": "", "reason": "not_sent", "date": DAY, "copies": 1, "amount": "1.05", "currency": "EUR", "note": "Not available"}
    assert mage["changes"][0]["kind"] == "replaced" and mage["changes"][0]["was"]["label"] == "Lonely Knight TLK-EN004"
    assert [(e["kind"], e["amount"], e["note"], e["date"]) for e in entry["extras"]] == [("shipping", "1.25", "", None), ("other", "1.00", "Tip", DAY)]
    assert [s["not_received"] for s in ok(api("GET", "/money/sellers", scope="read"))["sellers"] if s["name"] == "Kartenhaus Nord"] == [2]
    assert ok(api("GET", "/ledger/balance", scope="read"))["difference"] == "0.00"

    imports.operations.undo(done["operation_id"])
    assert stacks(imports) == before and detail(api, order)["original_total"] is None and detail(api, order)["total"] == "9.75"
    assert open(os.path.join(imports.store.data_dir, "main.json")).read().count("TDE-DE001") == files.count("TDE-DE001") == 0


def test_the_same_document_brings_nothing_back(imports, order, api):  # noqa: F811
    change(api, {"do": "remove", "line": "Lonely Knight"}, {"do": "change", "line": "Test Dragon", "to": {"condition": "EX"}})
    cards = stacks(imports)
    for text in (ORDER, ORDER.replace("Order #9200002\n", "Order #9200002\n\n")):
        view = read(imports, text)
        assert view.plan.duplicate_of == order and "already recorded" in view.plan.block_reason
    assert stacks(imports) == cards


def test_looking_changes_nothing_and_only_what_was_seen_is_saved(imports, order, api):  # noqa: F811
    before, entries = stacks(imports), len(imports.ledger.journal.operations)
    wish = {"do": "remove", "line": "Lonely Knight"}
    preview = look(api, wish)
    assert stacks(imports) == before and len(imports.ledger.journal.operations) == entries
    change(api, {"do": "tip", "amount": "0.50"})
    body = {"order": {"number": "9200002"}, "changes": [{"date": DAY, **wish}], "token": preview["token"]}
    late = api("POST", "/money/orders/change", body)
    assert late.status_code == 409 and "preview" in late.text and stacks(imports) == before


def test_the_same_request_counts_once(imports, order, api):  # noqa: F811
    body = {"order": {"number": "9200002"}, "changes": [{"do": "remove", "line": "Lonely Knight", "quantity": 1, "date": DAY}]}
    body["token"] = ok(api("POST", "/money/orders/change", body))["preview"]["token"]
    first, second = (ok(api("POST", "/money/orders/change", body, key="k-1")) for _ in range(2))
    assert first["result"]["operation_id"] == second["result"]["operation_id"] and second["result"]["replayed"]
    assert stacks(imports)[KNIGHT][0] == 1


def test_a_sold_copy_is_asked_about(imports, order, api):  # noqa: F811
    line = detail(api, order)["line_list"][1]
    ok(api("POST", "/ledger/transactions", {"type": "sell", "date": DAY, "lines": [{"item": line["item"], "quantity": 1, "amount": "3.00"}],
                                             }), 201)
    preview = look(api, {"do": "remove", "line": "Lonely Knight"})
    [question] = preview["questions"]
    assert preview["token"] is None and question["id"] == "1.used" and question["choices"] == [{"id": "rest", "words": "Change only the 1"}]
    refunded = {"do": "remove", "line": "Lonely Knight", "refund": "2.10"}  # said for both
    assert look(api, refunded)["questions"][0]["choices"] == [{"id": "rest", "words": "Change only the 1, with 1.05 EUR back"}]
    assert look(api, refunded, answers={"1.used": "rest"})["refunded"] == "1.05"
    change(api, {"do": "remove", "line": "Lonely Knight"}, answers={"1.used": "rest"})
    assert detail(api, order)["line_list"][1]["never_came"] == 1
    assert look(api, {"do": "remove", "line": "Lonely Knight"}, status=409)


def test_a_copy_that_was_moved_with_others_is_asked_about(imports, order, api):  # noqa: F811
    collection = imports.store.load_collection("main.json")
    [knight] = [v.entries for c in collection.cards for v in c.variants if v.set_code == "TLK-EN004"]
    knight[0].quantity = 1  # one was taken out by hand, and nobody can say which
    knight.append(knight[0].model_copy(update={"storage_location": "Box", "quantity": 3}))
    imports.store.save_collection(collection, "main.json")
    assert look(api, {"do": "remove", "line": "Lonely Knight", "quantity": 1})["questions"] == []  # the one left there is of this order
    [question] = look(api, {"do": "remove", "line": "Lonely Knight"})["questions"]
    assert question["id"] == "1.stack" and [c["words"] for c in question["choices"]] == [
        "3 in Box in main (EN, Excellent)", "None: leave the collection as it is"]
    before = stacks(imports)
    preview = look(api, {"do": "remove", "line": "Lonely Knight"}, answers={"1.stack": question["choices"][0]["id"]})
    assert "2 copies come out of Box in main" in preview["steps"][0]["words"][1]
    change(api, {"do": "remove", "line": "Lonely Knight"}, answers={"1.stack": "none"})
    assert stacks(imports) == before


@pytest.mark.parametrize("others", [False, True])
def test_what_happened_before_a_collection_was_renamed_counts(imports, order, api, monkeypatch, others):  # noqa: F811
    monkeypatch.setattr("src.core.changelog_manager.changelog_manager", imports.operations.changelog)
    collection = imports.store.load_collection("main.json")
    [knight] = [v.entries for c in collection.cards for v in c.variants if v.set_code == "TLK-EN004"]
    mine = knight[0].model_copy(update={"storage_location": "Box"})  # both were moved
    knight[:] = [mine]
    imports.store.save_collection(collection, "main.json")
    if others:  # took their place
        knight.append(mine.model_copy(update={"storage_location": "New", "quantity": 5}))
        imports.store.save_collection(collection, "main.json")
    imports.store.rename_collection("main.json", "between.json")
    imports.store.rename_collection("between.json", "other.json")
    imports.store.save_collection(Collection(name="Another"), "main.json")  # not meant
    preview = look(api, {"do": "remove", "line": "Lonely Knight"})
    words = " ".join(preview["steps"][0]["words"])
    if others:
        assert {c["words"] for c in preview["questions"][0]["choices"]} == {
            "2 in Box in other (EN, Excellent)", "5 in New in other (EN, Excellent)", "None: leave the collection as it is"}
    else:
        assert preview["questions"] == [] and "2 copies come out of Box in other" in words


def test_a_changed_order_leaves_with_the_cards_it_has_now(imports, order, api):  # noqa: F811
    change(api, {"do": "change", "line": "Test Dragon", "quantity": 1, "to": {"language": "German"}}, {"do": "remove", "line": "TLK-EN004", "quantity": 1},
           {"do": "replace", "line": "TLK-EN004", "to": {"name": "Test Mage", "code": "TDE-EN002", "rarity": "Ultra Rare"}},
           {"do": "add", "to": {"name": "Test Mage", "code": "TDE-EN002", "rarity": "Ultra Rare"}, "price": "0"})
    now = {key: count for key, (count, _) in stacks(imports).items() if key[-1] == "New"}
    assert sum(now.values()) == 4
    assert sum(line["removable"] for line in detail(api, order)["line_list"]) == 4
    gone = ok(api("DELETE", f"/purchases/{order}?remove_cards=true&release_sales=true"))
    assert gone["cards_removed"] == {"main.json": 4} and gone["warnings"] == []
    assert not [key for key in stacks(imports) if key[-1] == "New"]
    imports.operations.undo(gone["operation_id"])
    assert {key: count for key, (count, _) in stacks(imports).items() if key[-1] == "New"} == now


def test_an_order_can_be_changed_after_its_collection_was_deleted(imports, order, api, monkeypatch):  # noqa: F811
    monkeypatch.setattr("src.core.changelog_manager.changelog_manager", imports.operations.changelog)
    imports.store.delete_collection("main.json")
    preview, _ = change(api, {"do": "remove", "line": "Lonely Knight", "refund": "2.10"}, {"do": "change", "line": "Test Dragon", "to": {"language": "German"}})
    assert preview["questions"] == [] and "Your collection stays as it is" in " ".join(preview["steps"][0]["words"])
    assert detail(api, order)["line_list"][1]["never_came"] == 2


def test_a_deck_that_would_lose_a_card_is_asked_about(imports, order, api):  # noqa: F811
    from src.core.models import Deck

    imports.store.save_deck(Deck(name="Knights", main=[1004] * 5), "Knights.ydk")
    [question] = look(api, {"do": "remove", "line": "Lonely Knight", "quantity": 1})["questions"]
    assert question["id"] == "0.deck.1004" and "Knights" in question["words"]
    change(api, {"do": "remove", "line": "Lonely Knight", "quantity": 1}, answers={"0.deck.1004": "yes"})
    assert look(api, {"do": "change", "line": "Lonely Knight", "to": {"language": "DE"}})["questions"] == []


def test_which_order_line_and_printing_is_asked(imports, order, api):  # noqa: F811
    other = save(imports, read(imports, ORDER.replace("9200002", "9200003"), record_purchase=True, collection="main.json"))
    tip = {"do": "tip", "amount": "1"}
    [question] = look(api, tip, seller="kartenhaus nord", date="2026-11-03")["questions"]
    assert question["id"] == "order" and {c["id"] for c in question["choices"]} == {order, other}
    assert look(api, tip, answers={"order": other}, seller="Kartenhaus Nord", date="2026-11-03")["entry_id"] == other
    look(api, tip, status=404, number="1")
    [question] = look(api, {"do": "replace", "line": "Lonely Knight", "to": {"name": "Test Mage"}})["questions"]
    assert question["id"] == "1.printing" and len(question["choices"]) == 3
    [question] = look(api, {"do": "remove", "line": "e"})["questions"]
    assert question["id"] == "1.line" and len(question["choices"]) == 2


def test_something_added_goes_where_the_order_is(imports, order, api):  # noqa: F811
    _, done = change(api, {"do": "add", "to": {"item": "card:1002/v1002-2", "condition": "NM"}, "note": "Gift"},
                     {"do": "add", "to": {"kind": "accessory", "name": "50 Test Sleeves"}, "price": "2.00"})
    entry = detail(api, order)
    assert entry["total"] == "11.75" and entry["line_list"][2]["amount"] is None and entry["line_list"][2]["changes"][0]["kind"] == "added"
    assert stacks(imports)["TDE-EN002", "EN", "Near Mint", False, "New"] == (1, None)
    change(api, {"do": "change", "line": entry["line_list"][2]["id"], "to": {"first_edition": True}, "price": "0.50"})
    assert stacks(imports)["TDE-EN002", "EN", "Near Mint", True, "New"] == (1, 0.5)
    assert detail(api, order)["total"] == "11.75"  # what was paid is known


def test_on_the_way_changes_only_the_order(imports, order, api):  # noqa: F811
    waiting = save(imports, read(imports, ORDER.replace("9200002", "9200004"), record_purchase=True, collection="main.json", arrived=False))
    before = stacks(imports)
    change(api, {"do": "remove", "line": "Lonely Knight", "quantity": 1}, {"do": "change", "line": "Test Dragon", "to": {"language": "DE"}},
           {"do": "add", "to": {"item": "card:1002/v1002-2"}, "price": "1.00"}, number="9200004")
    assert stacks(imports) == before and [one["expected"] for one in detail(api, waiting)["line_list"]] == [2, 1, 1]
    ok(api("POST", f"/money/entries/{waiting}/arrived", {"received_on": DAY, "collection": "main.json"}))
    now = stacks(imports)
    assert now["TDE-DE001", "DE", "Near Mint", True, None][0] == 2 and now["TLK-EN004", "EN", "Excellent", False, None][0] == 1
    change(api, {"do": "change", "line": "Test Dragon", "to": {"language": "EN"}}, number="9200004")
    assert ("TDE-DE001", "DE", "Near Mint", True, None) not in stacks(imports)


def test_a_refund_of_the_whole_order_is_shared(imports, order, api):  # noqa: F811
    preview, _ = change(api, {"do": "refund", "amount": "2.00", "note": "Late"}, {"do": "refund", "line": "Test Dragon", "amount": "0.50"},
                        {"do": "other", "amount": "-0.25", "note": "Voucher"}, {"do": "other", "line": "Lonely Knight", "amount": "0.30"})
    assert (preview["total"], preview["refunded"], preview["paid"]) == ("9.80", "2.50", "7.30")
    entry = detail(api, order)
    assert [sum(float(one["amount"]) for one in line["gone"]) for line in entry["line_list"]] == [2.01, 0.49]
    assert entry["discounts"] == "0.25" and entry["line_list"][1]["amount"] == "2.40"
    listed = ok(api("GET", "/money/entries", scope="read", **{"from": DAY}))  # the money counts on the day it came back
    assert listed["totals"][0]["money_back"] == "2.50" and listed["totals"][0]["bought"] == "0.00"
    look(api, {"do": "refund", "amount": "900"}, status=409)


def test_refunds_count_only_in_the_month_the_money_came_back(order, api):  # noqa: F811
    change(api, {"do": "remove", "line": "TLK-EN004", "quantity": 1, "refund": "1.05", "date": "2026-11-30"},
           {"do": "refund", "amount": "1.00", "date": "2026-11-30"},
           {"do": "refund", "line": "Test Dragon", "amount": "0.50", "date": "2026-12-01"})

    def back(query):
        found = ok(api("GET", f"/money/entries?{query}", scope="read"))
        return next(one["money_back"] for one in found["totals"] if one["currency"] == "EUR")

    assert back("from=2026-11-01&to=2026-11-30") == "2.05"
    assert back("from=2026-12-01&to=2026-12-31") == "0.50"
    assert back("from=2026-11-01&to=2026-12-31&limit=1") == "2.55"
    assert back("to=2026-11-30&type=buy") == "2.05"
    assert back("to=2026-11-29&q=Kartenhaus%20Nord") == "0.00"
    assert back("q=Kartenhaus%20Nord&type=buy") == "2.55"
    assert detail(api, order)["refunded"] == "2.55"


def test_an_order_with_links_keeps_them_and_leaves_with_what_came(imports, service, world, api, monkeypatch):  # noqa: F811
    monkeypatch.setattr(common, "persistence_manager", lambda: imports.store)
    move(api)
    preview, _ = change(api, {"do": "remove", "line": "TDE-EN001", "quantity": 1, "date": "2026-10-09"},
                        {"do": "change", "line": "Test Card 2", "to": {"language": "DE"}, "date": "2026-10-09"}, id="plain")
    assert (preview["original_total"], preview["total"]) == ("12.45", "12.45")
    now = {k[:2]: v[0] for k, v in stacks(imports).items()}
    assert (now["TDE-EN001", "EN"], now["TDE-EN002", "EN"], now["TDE-DE002", "DE"]) == (2, 2, 1)
    entry = detail(api, "plain")
    assert [(one["collection"], one["added_to_collection"]) for one in entry["line_list"]] == [("main.json", True)] * 2 and len(entry["documents"]) == 1
    done = ok(api("DELETE", "/purchases/plain", remove_cards=True, release_sales=True))
    assert done["cards_removed"] == {"main.json": 3} 
    now = {k[:2]: v[0] for k, v in stacks(imports).items()}
    assert now["TDE-EN002", "EN"] == 2 and not {("TDE-EN001", "EN"), ("TDE-DE002", "DE")} & set(now)
    assert world.ledger.records(ORDER_CHANGES, OrderChanges) == {}


@pytest.mark.parametrize("wrong", [
    {"do": "remove"}, {"do": "tip"}, {"do": "tip", "amount": "-1"}, {"do": "replace", "line": "x", "to": {"language": "DE"}}, {"do": "change", "line": "x"},
    {"do": "remove", "line": "x", "price": "1"}, {"do": "add", "to": {"name": "x", "language": "Klingon"}}])
def test_a_wish_that_makes_no_sense_is_refused(imports, order, api, wrong):  # noqa: F811
    look(api, wrong, status=422)


def test_an_agent_reads_the_message_and_changes_the_order(evening):  # noqa: F811
    async def story(use, refused):
        draft = (await use("import_start", text=ORDER, options={"collection": "main.json", "record_purchase": True}))["draft"]
        await use("import_save", import_id=draft["id"], revision=draft["revision"], base=draft["base"], request_id="save")
        wish = {"order": {"seller": "Kartenhaus Nord", "date": "2026-11-03"},
                "changes": [{"do": "remove", "line": "Lonely Knight", "quantity": 1, "refund": "1.05", "date": DAY}, {"do": "tip", "amount": "1", "date": DAY}]}
        seen = await use("purchases_change", **wish)
        assert seen["saved"] is False and seen["paid"] == "9.70" and "not sent" in seen["steps"][0]["words"][0]
        done = await use("purchases_change", **wish, token=seen["token"], request_id="change")
        assert (done["original_total"], done["total"], done["refunded"]) == ("9.75", "10.75", "1.05") and "undo_apply" in done["undo"]
        await use("undo_apply", operation_id=done["operation_id"])
        assert (await use("purchases_change", **wish))["total_before"] == "9.75"

    evening.play(story)


def test_something_that_came_before_the_rest_goes_where_the_rest_will(service, imports, api, monkeypatch):  # noqa: F811
    monkeypatch.setattr(common, "persistence_manager", lambda: imports.store)
    order = save(imports, read(imports, ORDER, record_purchase=True, collection="main.json", default_storage="New", arrived=False))
    assert KNIGHT not in stacks(imports)
    change(api, {"do": "add", "to": {"name": "Test Mage", "code": "TDE-EN002", "rarity": "Ultra Rare"}, "price": "0", "arrived": True})
    assert detail(api, order)["on_the_way"] == 4
    assert [count for (code, *_, place), (count, _) in stacks(imports).items() if (code, place) == ("TDE-EN002", "New")] == [1]


@pytest.mark.parametrize("wrong", [{"do": "remove", "line": "TLK-EN004", "quantity": 1, "refund": "50"}, {"do": "tip", "amount": "1", "date": "2090-01-01"}])
def test_more_than_was_paid_and_days_to_come_are_refused(order, api, wrong):  # noqa: F811
    look(api, wrong, status=422)


def test_all_of_it_can_come_back_but_not_more(order, api):  # noqa: F811
    assert look(api, {"do": "remove", "line": "TLK-EN004", "refund": "3.35"}, {"do": "remove", "line": "TDE-EN001", "refund": "6.40"})["paid"] == "0.00"
    look(api, {"do": "remove", "line": "TLK-EN004", "refund": "3.35"}, {"do": "remove", "line": "TDE-EN001", "refund": "6.41"}, status=422)


def test_money_that_came_back_before_counts_for_the_line(order, api):  # noqa: F811
    change(api, {"do": "refund", "line": "TLK-EN004", "amount": "1.00"})
    assert look(api, {"do": "remove", "line": "TLK-EN004", "refund": "1.10"})["warnings"] == []
    [said] = look(api, {"do": "remove", "line": "TLK-EN004", "refund": "2.10"})["warnings"]
    assert "3.10" in said and "2.10" in said
    assert "came back in all" in str(look(api, {"do": "remove", "line": "TLK-EN004", "refund": "2.40"}, status=422))
    both = [{"do": "remove", "line": "TLK-EN004", "refund": "1.10"}, {"do": "refund", "amount": "1.00"}]
    assert look(api, *both)["warnings"] == []  # its share of what came back for the whole order is postage
    look(api, {"do": "refund", "line": "TLK-EN004", "amount": "2.40"}, status=409)  # copies that were kept
    assert look(api, {"do": "remove", "line": "TDE-EN001", "refund": "6.40"})["warnings"] == []


def test_every_amount_of_an_order_is_what_was_paid(order, api):  # noqa: F811
    change(api, {"do": "remove", "line": "TLK-EN004", "quantity": 1, "refund": "1.05"}, {"do": "refund", "amount": "1.00"}, {"do": "tip", "amount": "0.50"})
    def shown(query=""):
        return ok(api("GET", f"/money/entries?q=Kartenhaus%20Nord{query}", scope="read"))
    [row] = shown("&type=buy")["entries"]
    assert (row["total"], row["paid"], row["original_total"]) == ("10.25", "8.20", "9.75")
    for found in (shown("&type=buy"), shown()):  # the entries of the money are among them, or not: it counts once
        [sums] = found["totals"]
        assert (sums["bought"], sums["money_back"]) == ("10.25", "2.05")
    [seller] = [s for s in ok(api("GET", "/money/sellers", scope="read"))["sellers"] if s["name"] == "Kartenhaus Nord"]
    assert [one["amount"] for one in seller["spent"]] == ["8.20"]


def test_sealed_products_of_an_order(imports, order, api):  # noqa: F811
    box = {"kind": "sealed", "name": "Test Defenders Booster Box", "language": "EN"}
    change(api, {"do": "add", "to": box, "price": "50"}, answers={"1.product": "new"})
    cards = stacks(imports)
    change(api, {"do": "change", "line": "Booster Box", "to": {"language": "DE"}})
    change(api, {"do": "replace", "line": "Booster Box", "to": {"kind": "sealed", "name": "Test Starter Tin"}, "price": "20"}, answers={"1.product": "new"})
    assert stacks(imports) == cards
    line = detail(api, order)["line_list"][-1]
    assert (line["item"]["kind"], line["amount"]) == ("sealed", "20.00") and "Test Starter Tin" in line["label"]
    change(api, {"do": "replace", "line": "Starter Tin", "to": {"name": "Test Mage", "code": "TDE-EN002", "rarity": "Ultra Rare"}})
    assert sum(count for count, _ in stacks(imports).values()) == sum(count for count, _ in cards.values()) + 1


def test_an_agent_reads_why_something_was_not_found(evening):  # noqa: F811
    async def story(use, refused):
        text = await refused("purchases_change", order={"number": "4711"}, changes=[{"do": "tip", "amount": "1"}])
        assert "No purchase fits this order" in text
        draft = (await use("import_start", text=ORDER, options={"collection": "main.json", "record_purchase": True}))["draft"]
        await use("import_save", import_id=draft["id"], revision=draft["revision"], base=draft["base"], request_id="save")
        for change, why in (({"do": "remove", "line": "Blue Something"}, "'Blue Something' is not in"), ({"do": "add", "to": {"name": "Blue Something"}}, "Blue Something")):
            text = await refused("purchases_change", order={"number": "9200002"}, changes=[change])
            assert why in text

    evening.play(story)


@pytest.fixture
def two_ids(monkeypatch):
    """The order names every printing by another id than the collection does; the catalog knows that they are the same."""
    cards = {card.id: card for card in CARDS}
    monkeypatch.setattr(printing_ids.printing_ids, "_catalog", lambda: SimpleNamespace(times_shown={}, get_card=lambda number: cards.get(number)))
    made = CardInput.item

    def item(self):
        found = made(self)
        return found.model_copy(update={"key": f"{found.key}-bought"}) if self.condition else found

    monkeypatch.setattr(CardInput, "item", item)


def test_cards_that_the_collection_has_under_another_id_are_found(two_ids, imports, order, api):  # noqa: F811
    before = stacks(imports)
    assert [line["item"]["key"].endswith("-bought") for line in detail(api, order)["line_list"]] == [True, True]

    def lines():
        return [(v.set_code, v.rarity) for c in imports.store.load_collection("main.json").cards for v in c.variants]
    assert "-bought" not in open(os.path.join(imports.store.data_dir, "main.json")).read()
    known = lines()
    _, done = change(api, {"do": "remove", "line": "Lonely Knight", "quantity": 1}, {"do": "change", "line": "Test Dragon", "to": {"condition": "GD"}},
                     {"do": "change", "line": "Test Dragon", "quantity": 1, "to": {"condition": "EX"}},
                     {"do": "change", "line": "Lonely Knight", "price": "0.80"})
    now = stacks(imports)
    assert now[KNIGHT] == (1, 0.8) and DRAGON not in now
    assert [now["TDE-EN001", "EN", condition, True, "New"][0] for condition in ("Good", "Excellent")] == [1, 1]
    assert sum(count for count, _ in now.values()) == sum(count for count, _ in before.values()) - 1
    assert sorted(lines()) == sorted(known)  # no printing got a second line under the id of the purchase
    imports.operations.undo(done["operation_id"])
    assert stacks(imports) == before


@pytest.mark.parametrize("first", [True, False])
@pytest.mark.parametrize("back, shared, expected", [("2.10", "1.00", (665, 210)), ("3.35", None, (640, 335)),
                                                    ("1.00", "8.75", (0, 100))])
def test_postage_and_a_shared_refund_follow_the_copies_kept(imports, order, api, first, back, shared, expected):  # noqa: F811
    steps = [{"do": "remove", "line": "Lonely Knight", "quantity": 2, "refund": back}]
    if shared:
        steps.append({"do": "refund", "amount": shared})
    preview, done = change(api, *(steps if first else steps[::-1]))
    book = imports.ledger.book()
    assert tuple(lot.cost for lot in book.lots.values() if lot.transaction_id == order) == expected
    assert book.movements[0].result == 0
    assert book.balance()["difference"] == 0
    assert preview["paid"] == f"{expected[0] / 100:.2f}"
    imports.operations.undo(done["operation_id"])
    assert [lot.cost for lot in imports.ledger.book().lots.values()] == [734, 241]


def test_order_detail_and_profit_agree_after_a_shared_refund_and_partial_delivery(imports, order, api):  # noqa: F811
    change(api, {"do": "refund", "amount": "1.00"})
    change(api, {"do": "remove", "line": "Lonely Knight", "refund": "2.10"})
    entry = detail(api, order)
    dragon, knight = entry["line_list"]
    assert entry["paid"] == "6.65"
    assert (dragon["share_of_extras"], knight["share_of_extras"]) == ("1.25", "0.00")
    assert [[one["amount"] for one in row["gone"]] for row in (dragon, knight)] == [["1.00"], ["2.10"]]


def test_sold_cost_changes_only_on_commit_and_is_restored_by_undo(imports, order, api):  # noqa: F811
    line = detail(api, order)["line_list"][0]
    ok(api("POST", "/ledger/transactions", {"type": "sell", "date": DAY,
                                             "lines": [{"item": line["item"], "quantity": 1, "amount": "4.00"}]}), 201)
    body = {"order": {"number": "9200002"}, "changes": [
        {"do": "refund", "date": DAY, "amount": "1.00"},
        {"do": "remove", "date": DAY, "line": "Lonely Knight", "refund": "2.10"}]}
    preview = ok(api("POST", "/money/orders/change", body))["preview"]
    assert preview["paid"] == "6.65"
    assert imports.ledger.book().movements[0].cost == 367
    body["token"] = preview["token"]
    first, again = [ok(api("POST", "/money/orders/change", body, key="cost-replay"))["result"] for _ in range(2)]
    assert first["operation_id"] == again["operation_id"] and again["replayed"]
    sold, lost = imports.ledger.book().movements
    assert (sold.cost, sold.result, lost.result) == (333, 67, 0)
    assert imports.ledger.book().balance()["in_stock"] == 332
    imports.operations.undo(first["operation_id"])
    assert imports.ledger.book().movements[0].cost == 367


def test_named_credits_are_never_combined_into_a_shared_credit(imports, order, api):  # noqa: F811
    change(api, {"do": "refund", "line": "Test Dragon", "amount": "0.75"},
           {"do": "refund", "line": "Lonely Knight", "amount": "0.25"},
           {"do": "remove", "line": "Lonely Knight", "refund": "2.10"})
    book = imports.ledger.book()
    assert [lot.cost for lot in book.lots.values()] == [690, 185]
    assert book.movements[0].result == 25
    assert book.balance()["difference"] == 0


def beside(imports, first):  # noqa: F811
    """A stack spelled ``en`` next to the order's ``EN`` stack of the dragon."""
    collection = imports.store.load_collection("main.json")
    variant = next(v for c in collection.cards for v in c.variants if v.set_code == "TDE-EN001" and v.entries[0].storage_location == "New")
    mine = variant.entries[0]
    other = mine.model_copy(update={"language": "en", "quantity": 2, "purchase_price": 0.25, "purchase_date": "2025-01-01"})
    variant.entries.insert(0 if first else 1, other)
    imports.store.save_collection(collection, "main.json")


def dragon_stacks(imports):  # noqa: F811
    return sorted((e.language, e.quantity, e.purchase_price, e.purchase_date)
                  for c in imports.store.load_collection("main.json").cards for v in c.variants if v.set_code == "TDE-EN001"
                  for e in v.entries if e.storage_location == "New")


@pytest.mark.parametrize("first", [True, False], ids=["small first", "small last"])
def test_a_copy_that_leaves_an_order_is_taken_from_its_own_spelling(imports, order, api, first):  # noqa: F811
    beside(imports, first)
    before = dragon_stacks(imports)
    _, done = change(api, {"do": "remove", "line": "Test Dragon", "quantity": 1, "refund": "3.20"})
    assert [one[:3] for one in dragon_stacks(imports)] == [("EN", 1, 3.2), ("en", 2, 0.25)]
    imports.operations.undo(done["operation_id"])
    assert dragon_stacks(imports) == before


@pytest.mark.parametrize("first", [True, False], ids=["small first", "small last"])
def test_a_new_price_of_an_order_goes_on_its_own_spelling(imports, order, api, first):  # noqa: F811
    beside(imports, first)
    before = dragon_stacks(imports)
    _, done = change(api, {"do": "change", "line": "Test Dragon", "price": "4.00"})
    assert [one[:3] for one in dragon_stacks(imports)] == [("EN", 2, 4.0), ("en", 2, 0.25)]
    imports.operations.undo(done["operation_id"])
    assert dragon_stacks(imports) == before


def test_an_old_order_that_says_capitals_finds_its_stack_in_small_letters(imports, order, api, monkeypatch):  # noqa: F811
    """Where only the order's own items say where the cards are, as for one from before the history of operations."""
    collection = imports.store.load_collection("main.json")
    for card_there in collection.cards:
        for variant in card_there.variants:
            for entry in variant.entries:
                entry.language = "en"
    imports.store.save_collection(collection, "main.json")
    lines = detail(api, order)["line_list"]
    at = imports._entries().purchases.get_order(order).created_at
    said = {lines[0]["id"]: [("main.json", ("Near Mint", "EN", True, "New", None), 2, at, None)]}
    monkeypatch.setattr("src.services.order_changes._Work._placed", lambda work: dict(said))
    change(api, {"do": "remove", "line": "Test Dragon", "quantity": 1, "refund": "3.20"})
    assert stacks(imports)["TDE-EN001", "en", "Near Mint", True, "New"][0] == 1
