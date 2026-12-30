"""Older files write a language in small letters (``en``). It is the same language wherever a stack is looked for or
made (#725); nothing is rewritten by reading. Invented cards."""

import json
from types import SimpleNamespace

import pytest

from src.core.models import CollectionEntry, CollectionVariant
from src.services.collection_editor import CollectionEditor
from src.services.collection_operations import EntryRef, find_entry
from src.services.purchase_import import remove_order_cards
from src.services.purchase_models import PurchaseItem
from src.services.scan_saving import ScanSaver, stack_key
from src.services.scan_session import ScanItem
from tests.collection_env import make, owned
from tests.test_collection_changes import ENTRY, app, log, server  # noqa: F401

BASE = "/api/v1/collections/Main.json"


def held(app):  # noqa: F811
    with open(app.pm.data_dir + "/Main.json") as file:
        data = json.load(file)
    return sorted((e["language"], e["quantity"], e["storage_location"] or "") for c in data["cards"] for v in c["variants"] for e in v["entries"])


def write(app, *entries):  # noqa: F811
    path = app.pm.data_dir + "/Main.json"
    with open(path) as file:
        data = json.load(file)
    data["cards"][0]["variants"][0]["entries"] = [{"condition": "Near Mint", **entry} for entry in entries]
    with open(path, "w") as file:
        json.dump(data, file)


@pytest.fixture
def old(app):  # noqa: F811
    write(app, {"quantity": 3, "language": "en"})
    return app


def post(app, path, body, status=200, method="POST"):  # noqa: F811
    answer = app.client.request(method, BASE + path, json=body)
    assert answer.status_code == status, answer.text
    return answer


def batch(app, *steps):  # noqa: F811
    return post(app, "/batch", {"operations": list(steps)})


def test_reading_rewrites_nothing(old):
    before = open(old.pm.data_dir + "/Main.json", "rb").read()
    assert old.client.get(BASE).status_code == 200
    assert open(old.pm.data_dir + "/Main.json", "rb").read() == before


@pytest.mark.parametrize("language", ["en", "EN", " En "])
def test_one_more_goes_on_the_stack_that_is_there(old, language):
    batch(old, {"op": "add", "quantity": 1, "language": language, **ENTRY})
    assert held(old) == [("en", 4, "")]


def test_a_new_number_replaces_the_old_one_and_adds_no_second_stack(old):
    batch(old, {"op": "set", "quantity": 2, "language": "EN", "expected_quantity": 3, **ENTRY})
    assert held(old) == [("en", 2, "")]


@pytest.mark.parametrize("language", ["en", "EN"])
def test_the_stack_is_found_to_change_move_and_remove(old, language):
    seen = {**ENTRY, "language": language, "expected_quantity": 3}
    post(old, "/entries", {"entry": seen, "changes": {"language": "EN", "purchase_price": 1}}, method="PATCH")
    assert held(old) == [("en", 3, "")]  # the same language: not spelled anew
    post(old, "/entries/move", {"entry": {**seen}, "to_storage": "Box", "quantity": 1})
    assert held(old) == [("en", 1, "Box"), ("en", 2, "")]
    batch(old, {"op": "remove", "entry": {**ENTRY, "language": language}})
    assert held(old) == [("en", 1, "Box")]


def test_removing_by_language_finds_it(old):
    assert old.client.delete(f"{BASE}/cards/1", params={"language": "EN"}).status_code == 200
    assert held(old) == []


def test_both_spellings_nothing_is_joined_and_each_is_found_as_it_is_spelled(app):  # noqa: F811
    write(app, {"quantity": 3, "language": "en"}, {"quantity": 1, "language": "EN"})
    batch(app, {"op": "add", "quantity": 1, "language": "EN", **ENTRY})
    assert held(app) == [("EN", 2, ""), ("en", 3, "")]
    answer = post(app, "/entries", {"entry": {**ENTRY, "expected_quantity": 3}, "changes": {"quantity": 1}}, 409, method="PATCH")
    assert "2 copies now, not 3" in answer.text  # the stack that was named, and no other that happens to hold that number
    post(app, "/entries", {"entry": {**ENTRY, "language": "en", "expected_quantity": 3}, "changes": {"quantity": 1}}, method="PATCH")
    assert held(app) == [("EN", 2, ""), ("en", 1, "")]
    post(app, "/entries", {"entry": {**ENTRY, "language": "en", "expected_quantity": 1}, "changes": {"quantity": 5}}, method="PATCH")
    assert held(app) == [("EN", 2, ""), ("en", 5, "")]


BOTH = [("EN", 1, 5.0, "2026-01-01"), ("en", 1, 1.0, "2025-01-01")]
STACK = {"en": {"language": "en", "quantity": 1, "purchase_price": 1.0, "purchase_date": "2025-01-01"},
         "EN": {"language": "EN", "quantity": 1, "purchase_price": 5.0, "purchase_date": "2026-01-01"}}


def priced(app):  # noqa: F811
    with open(app.pm.data_dir + "/Main.json") as file:
        data = json.load(file)
    return sorted((e["language"], e["quantity"], e["purchase_price"], e["purchase_date"]) for c in data["cards"] for v in c["variants"] for e in v["entries"])


@pytest.mark.parametrize("chosen", ["en", "EN"])
@pytest.mark.parametrize("order", [("en", "EN"), ("EN", "en")], ids=["small first", "capitals first"])
@pytest.mark.parametrize("how", ["remove", "move", "edit", "delete"])
def test_the_chosen_stack_and_no_other(app, log, how, order, chosen):  # noqa: F811
    write(app, *(STACK[one] for one in order))
    other = "EN" if chosen == "en" else "en"
    entry = {**ENTRY, "language": chosen, "expected_quantity": 1}
    if how == "remove":
        done = post(app, "/batch?response=summary", {"operations": [{"op": "remove", "entry": entry}]}).json()
    elif how == "move":
        done = post(app, "/entries/move?response=summary", {"entry": entry, "to_storage": "Box", "quantity": 1}).json()
    elif how == "edit":
        done = post(app, "/entries?response=summary", {"entry": entry, "changes": {"quantity": 0}}, method="PATCH").json()
    else:
        done = post(app, f"/cards/1?response=summary&language={chosen}", None, method="DELETE").json()
    left = [one for one in BOTH if one[0] == other]
    assert [one for one in priced(app) if how != "move" or one[0] == other] == left
    if how == "move":
        with open(app.pm.data_dir + "/Main.json") as file:
            [moved] = [e for c in json.load(file)["cards"] for v in c["variants"] for e in v["entries"] if e["storage_location"] == "Box"]
        assert (moved["language"], moved["purchase_price"]) == (chosen, STACK[chosen]["purchase_price"])
    undo(app, done)
    assert priced(app) == BOTH


@pytest.mark.parametrize("order", [("en", "EN"), ("EN", "en")], ids=["small first", "capitals first"])
def test_copies_taken_from_a_storage_leave_the_spelled_stack_first(order):
    variant = CollectionVariant(variant_id="v", set_code="AAA-EN001", rarity="Common",
                                entries=[CollectionEntry(**{**STACK[one], "quantity": 2}) for one in order])
    collection = SimpleNamespace(cards=[SimpleNamespace(card_id=1, variants=[variant])])
    CollectionEditor.remove_from_storage(collection, 1, "v", language="EN", condition="Near Mint", first_edition=False,
                                         storage_location=None, quantity=1)
    assert sorted((e.language, e.quantity) for e in variant.entries) == [("EN", 1), ("en", 2)]


def test_undo_gives_the_old_stack_back(old, log):  # noqa: F811
    done = post(old, "/batch?response=summary", {"operations": [{"op": "add", "quantity": 1, "language": "EN", **ENTRY}]}).json()
    assert old.client.post("/api/v1/undo", json={"operation_id": done["undo_id"]}).status_code == 200
    assert held(old) == [("en", 3, "")]


def test_a_stack_that_is_made_has_capitals():
    collection = make("m", owned(1, {"quantity": 1, "language": "en", "condition": "Good"}))
    variant = collection.cards[0].variants[0]
    CollectionEditor.apply_change(collection, SimpleNamespace(id=1, name="Card 1"), variant.set_code, variant.rarity, "de", 1,
                                  "Near Mint", False, variant_id=variant.variant_id, mode="ADD")
    assert sorted(e.language for e in variant.entries) == ["DE", "en"]


def test_counting_and_taking_from_storage_know_both_spellings():
    variant = CollectionVariant(variant_id="v", set_code="TST-EN001", rarity="Common",
                                entries=[CollectionEntry(quantity=2, language="en"), CollectionEntry(quantity=1, language="EN")])
    collection = make("m", owned(1))
    collection.cards[0].variants = [variant]
    assert CollectionEditor.get_total_quantity(collection, 1, "v", language="EN") == 3
    assert CollectionEditor.remove_from_storage(collection, 1, "v", language="EN", condition="Near Mint", first_edition=False, storage_location=None) == 3


@pytest.mark.parametrize("stored", ["en", "EN"])
def test_an_order_that_says_capitals_finds_its_stack_in_either_spelling(stored):
    """Without any history, as for an old order."""
    variant = CollectionVariant(variant_id="v", set_code="AAA-EN001", rarity="Common",
                                entries=[CollectionEntry(language=stored, quantity=3, first_edition=False)])
    card = SimpleNamespace(card_id=1, variants=[variant])
    item = PurchaseItem(kind="card", card_id=1, variant_id="v", quantity=2, condition="Near Mint", language="EN", first_edition=False,
                        collection="m.json", added_to_collection=True)
    order = SimpleNamespace(items=[item])
    assert remove_order_cards(SimpleNamespace(cards=[card]), order, "m.json") == (2, [])
    assert [(entry.language, entry.quantity) for entry in variant.entries] == [(stored, 1)]


def test_another_card_in_capitals_does_not_hide_the_small_letters():
    """What an order calls "EN" is looked up where this printing lies and lay, not in the whole collection."""
    def printing(card_id, variant_id, language):
        variant = CollectionVariant(variant_id=variant_id, set_code="AAA-EN001", rarity="Common",
                                    entries=[CollectionEntry(language=language, quantity=2, first_edition=False)])
        return SimpleNamespace(card_id=card_id, variants=[variant])

    cards = [printing(1, "v", "en"), printing(2, "w", "EN")]
    item = PurchaseItem(kind="card", card_id=1, variant_id="v", quantity=1, condition="Near Mint", language="EN", first_edition=False,
                        collection="m.json", added_to_collection=True)
    # the history of another printing of the same card says "EN" too
    other = {"card_id": 1, "variant_id": "x", "condition": "Near Mint", "language": "EN", "first_edition": False, "quantity": 1}
    changes = [{"timestamp": "2026-01-01T00:00:00+00:00", "before": {"cards": {}}, "after": {"cards": {"x": other}}}]
    assert remove_order_cards(SimpleNamespace(cards=cards), SimpleNamespace(items=[item]), "m.json", changes) == (1, [])
    assert [entry.quantity for card in cards for entry in card.variants[0].entries] == [1, 2]


def test_a_scanned_card_goes_onto_it_and_its_picture_links_there():
    collection = make("m", owned(1, {"quantity": 1, "language": "en", "condition": "Near Mint"}))
    variant = collection.cards[0].variants[0]
    item = ScanItem(id="i", order=1, created_at="2026-01-01T00:00:00", changed_at="2026-01-01T00:00:00", state="ready", card_id=1,
                    name="Card 1", set_code=variant.set_code, rarity=variant.rarity, image_id=1, variant_id=variant.variant_id,
                    language="EN", first_edition=False)
    ScanSaver._add(collection, [item])
    [entry] = variant.entries
    assert (entry.language, entry.quantity, entry.scanned_at) == ("en", 2, item.created_at)

    saver = ScanSaver.__new__(ScanSaver)
    saver.session = SimpleNamespace(state=SimpleNamespace(items={}))
    store = SimpleNamespace(load_collection=lambda name: collection)
    saver.operations = lambda: SimpleNamespace(store=store)
    saved = item.model_copy(update={"collection": "m.json"})
    assert saver._place(saved, {}) == stack_key(saved).replace("|EN|", "|en|")


def total(app):  # noqa: F811
    return sum(quantity for _language, quantity, _storage in held(app))


def undo(app, answer):  # noqa: F811
    again = app.client.post("/api/v1/undo", json={"operation_id": answer["undo_id"]})
    assert again.status_code == 200, again.text


def summary(app, method, path, body):  # noqa: F811
    return post(app, f"{path}?response=summary", body, method=method).json()


@pytest.mark.parametrize("numbers", [(2, 2), (3, 1), (1, 3)])
@pytest.mark.parametrize("language", ["en", "EN"])
@pytest.mark.parametrize("counted", [True, False])
def test_two_spellings_in_one_place_lose_and_double_nothing(app, log, numbers, language, counted):  # noqa: F811
    small, big = numbers
    before = [("EN", big, ""), ("en", small, "")]
    write(app, {"quantity": small, "language": "en"}, {"quantity": big, "language": "EN"})
    mine, other = (small, big) if language == "en" else (big, small)
    other_spelling = "EN" if language == "en" else "en"
    ref = {**ENTRY, "language": language, **({"expected_quantity": mine} if counted else {})}

    # Remove the whole stack that was named, and take that back.
    done = summary(app, "PATCH", "/entries", {"entry": ref, "changes": {"quantity": 0}})
    assert held(app) == [(other_spelling, other, "")]
    undo(app, done)
    assert held(app) == before

    # Add one and take it back.
    done = summary(app, "POST", "/batch", {"operations": [{"op": "add", "quantity": 1, "language": language, **ENTRY}]})
    assert total(app) == small + big + 1
    undo(app, done)
    assert held(app) == before

    # Move the whole stack, then one copy of it, and take both back.
    for copies in (mine, 1):
        done = summary(app, "POST", "/entries/move", {"entry": ref, "to_storage": "Box", "quantity": copies})
        assert total(app) == small + big
        undo(app, done)
        assert held(app) == before


def test_moved_onto_the_other_spelling_they_are_one_stack_and_undo_parts_them(app, log):  # noqa: F811
    before = [("EN", 2, "Box"), ("en", 3, "")]
    write(app, {"quantity": 3, "language": "en"}, {"quantity": 2, "language": "EN", "storage_location": "Box"})
    done = summary(app, "POST", "/entries/move", {"entry": {**ENTRY, "language": "en"}, "to_storage": "Box", "quantity": 3})
    assert held(app) == [("EN", 5, "Box")]
    undo(app, done)
    assert held(app) == before


def test_removing_by_code_and_rarity_however_they_are_written(old):
    """The id of a printing ignores how its code and rarity are written; naming them does too."""
    assert old.client.delete(f"{BASE}/cards/1", params={"set_code": "aaa-en001", "rarity": "COMMON"}).status_code == 200
    assert held(old) == []
