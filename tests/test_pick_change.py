"""Copies picked by hand get another language, condition or edition. Everything is invented."""

import io
import random
from collections import Counter

import pytest
from PIL import Image

from src.core.audit_snapshots import entry_rows
from src.api import common
from src.core.models import ApiCard, ApiCardImage, ApiCardSet, Collection, CollectionCard, CollectionEntry, CollectionVariant, StorageDefinition
from src.core.stack_cost import entry_cost
from src.core.utils import generate_variant_id
from src.mcp.server import build_server
from src.services.card_scans import CardScans
from tests.ledger_helpers import world  # noqa: F401
from tests.test_collection_changes import _change, _send, _state, _undo, app, log  # noqa: F401
from tests.test_ledger_api import api, ok  # noqa: F401
from tests.test_ledger_results import results  # noqa: F401
from tests.test_mcp_server import app_env, run  # noqa: F401
from tests.test_printing_correction import OLD, _state as _paid_state, shop  # noqa: F401
from tests.web_helpers import server  # noqa: F401

FILE = "Main.json"


def _id(card, code):
    return generate_variant_id(card, code, "Common", card)


def _save(app, *cards):  # noqa: F811
    """``cards``: ``(number, {set code: [entries]})``."""
    app.pm.save_collection(Collection(name="Main", storage_definitions=[StorageDefinition(name="Box"), StorageDefinition(name="Blue")], cards=[
        CollectionCard(card_id=number, name=f"Card {number}", variants=[
            CollectionVariant(variant_id=_id(number, code), set_code=code, rarity="Common", image_id=number, entries=entries)
            for code, entries in printings.items()]) for number, printings in cards]), FILE)


def _pick(entry, card=1, code="AAA-EN001", copies=None, german=False, **changes):
    """What the page sends for one line."""
    seen = {"card_id": card, "variant_id": _id(card, code), "expected_quantity": entry.quantity,
            **{name: getattr(entry, name) for name in ("condition", "language", "first_edition", "storage_location", "storage_position")}}
    return {"op": "edit", "entry": seen, "changes": {**changes, **({"language": "DE"} if german else {})}, **({"copies": copies} if copies else {}),
            **({"printing": {"set_code": code.replace("-EN", "-DE"), "rarity": "Common", "image_id": card, "exact_code": True}} if german else {})}


def _stacks(app):  # noqa: F811
    return {(card.card_id, variant.set_code, entry.language, entry.condition, entry.first_edition, entry.storage_location, entry.storage_position): entry
            for card in app.pm.load_collection(FILE).cards for variant in card.variants for entry in variant.entries}


def _events(app):  # noqa: F811
    return len(app.client.get("/api/v1/history/events").json()["events"])


def _full(**more):
    return CollectionEntry(**{"quantity": 3, "storage_location": "Box", "storage_position": "P1-S2", "purchase_price": 2.5,
                              "market_value": 4.0, "purchase_date": "2026-03-04", "scanned_at": "2026-03-05T10:00:00Z", **more})


def test_only_the_chosen_fields_of_the_picked_copies_change(app, log):  # noqa: F811
    picked, other, card_two = _full(), _full(storage_location="Blue"), _full()
    _save(app, (1, {"AAA-EN001": [picked, other]}), (2, {"AAA-EN001": [card_two]}))
    before = _state(app)
    told = _events(app)
    change = _change(app, "POST", "/batch", {"operations": [_pick(picked, german=True, condition="Good", first_edition=True)], "description": "Changed 3 copies"})
    now = _stacks(app)
    assert now.pop((1, "AAA-DE001", "DE", "Good", True, "Box", "P1-S2")).model_dump() == {
        **picked.model_dump(), "language": "DE", "condition": "Good", "first_edition": True}
    assert [entry.model_dump() for entry in now.values()] == [other.model_dump(), card_two.model_dump()]
    assert _events(app) == told + 1  # one line in History for the whole step
    _undo(app, change)
    assert _state(app) == before


def test_the_scan_of_a_picked_copy_goes_along_and_comes_back(app, log):  # noqa: F811
    one, two, stays = _full(), _full(storage_location="Blue"), _full(condition="Played")
    _save(app, (1, {"AAA-EN001": [one, two, stays]}))
    scans = CardScans(app.pm)
    out = io.BytesIO()
    Image.new("RGB", (70, 100)).save(out, "JPEG")
    keys = list(entry_rows(app.pm.load_collection(FILE).cards))
    made = [scans.add(out.getvalue(), 1, link={"file": FILE, "key": key})["scan_id"] for key in keys]

    def linked():
        links = [scans.get(scan)["link"] for scan in made]
        return [link and not link["gone_at"] and link["key"] for link in links]

    assert linked() == keys
    change = _change(app, "POST", "/batch", {"operations": [_pick(one, german=True), _pick(two, german=True)]})
    german = [key.replace(_id(1, "AAA-EN001"), _id(1, "AAA-DE001")).replace("|EN|", "|DE|") for key in keys[:2]]
    assert linked() == [*german, keys[2]]
    _undo(app, change)
    assert linked() == keys


def test_what_was_paid_goes_along_with_the_picked_copies_only(shop, api):  # noqa: F811
    shop.collection("a.json", ("Box", 3, "Near Mint"), ("Blue", 2, "Near Mint"))
    shop.order("a.json", 5, 4.0, shipping=1.0)
    before = _paid_state(shop)
    german = {"set_code": "TDE-DE001", "rarity": "Common", "image_id": 1001}
    change = ok(api("POST", "/collections/a.json/batch", {"operations": [
        {"op": "edit", "entry": {"card_id": 1001, "variant_id": OLD, "storage_location": place, "expected_quantity": there}, "copies": copies,
         "changes": {"language": "DE"}, "printing": german} for place, there, copies in (("Box", 3, 1), ("Blue", 2, 2))]}, response="summary"))
    assert shop.money() == ("21.00", 0)
    assert sorted((code, copies) for code, _rarity, copies, _price in shop.paid()) == [("TDE-DE001", 1), ("TDE-DE001", 2), ("TDE-EN001", 2)]
    shop.undo(change)
    assert _paid_state(shop) == before


def test_a_part_of_a_stack_leaves_the_rest(app, log):  # noqa: F811
    stack = _full(quantity=5)
    _save(app, (1, {"AAA-EN001": [stack]}))
    before = _state(app)
    change = _change(app, "POST", "/batch", {"operations": [_pick(stack, copies=2, condition="Played")]})
    now = _stacks(app)
    assert {key[3]: entry.quantity for key, entry in now.items()} == {"Near Mint": 3, "Played": 2}
    for entry in now.values():
        assert (entry.storage_location, entry.storage_position, entry.purchase_price, entry.purchase_date, entry.scanned_at) == (
            "Box", "P1-S2", 2.5, "2026-03-04", "2026-03-05T10:00:00Z")
    _undo(app, change)
    assert _state(app) == before


@pytest.mark.parametrize("german", [False, True])
def test_copies_that_become_equal_are_counted_together_and_come_apart_again(app, log, german):  # noqa: F811
    good, played, there = _full(quantity=2, condition="Good"), _full(quantity=1, condition="Played", purchase_price=None), _full(quantity=4, purchase_price=1.0)
    aim = "AAA-DE001" if german else "AAA-EN001"
    if german:
        there.language = "DE"
    printings = {"AAA-EN001": [good, played], "AAA-DE001": [there]} if german else {"AAA-EN001": [good, played, there]}
    _save(app, (1, printings))
    before = _state(app)
    change = _change(app, "POST", "/batch", {"operations": [_pick(one, german=german, condition="Near Mint") for one in (good, played)]})
    ((key, entry),) = _stacks(app).items()
    assert key[1] == aim and entry.quantity == 7
    assert entry_cost(entry).priced == 6 and entry_cost(entry).total == pytest.approx(2 * 2.5 + 4 * 1.0)
    _undo(app, change)
    assert _state(app) == before


@pytest.fixture
def pictured(app, monkeypatch):  # noqa: F811
    """Card 1 has two artworks; ZZZ is only printed with the second one. The catalog knows no picture of card 2."""
    def printing(code, image):
        return ApiCardSet(variant_id=generate_variant_id(1, code, "Common", image), set_name="Test Set", set_code=code, set_rarity="Common", image_id=image)

    async def cards():
        return [ApiCard(id=1, name="Card 1", type="", frameType="", desc="", card_sets=[printing("AAA-EN001", 1), printing("AAA-EN001", 5), printing("ZZZ-EN001", 5)],
                        card_images=[ApiCardImage(id=number, image_url="", image_url_small="") for number in (1, 5)]),
                ApiCard(id=2, name="Card 2", type="", frameType="", desc="")]

    monkeypatch.setattr(common, "card_database", cards)
    _save(app)
    return app


def _pictures(app, card=1):  # noqa: F811
    return sorted(((variant.set_code, variant.image_id, entry.quantity) for one in app.pm.load_collection(FILE).cards if one.card_id == card
                  for variant in one.variants for entry in variant.entries), key=lambda one: (one[0], one[1] or 0))


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("first, second", [({}, {"image_id": 1}), ({"image_id": 1}, {}), ({}, {})])
def test_added_with_and_without_a_picture_number_is_one_stack(pictured, log, batch, first, second):
    def add(more):
        one = {"card_id": 1, "set_code": "AAA-EN001", "rarity": "Common", "quantity": 2, **more}
        return _change(pictured, "POST", "/batch", {"operations": [{"op": "add", **one}]}) if batch else _change(pictured, "POST", "/cards", one)

    states, changes = [_state(pictured)], []
    for more in (first, second):
        changes.append(add(more))
        states.append(_state(pictured))
    assert _pictures(pictured) == [("AAA-EN001", 1, 4)]
    for change, before in zip(reversed(changes), reversed(states[:-1])):
        _undo(pictured, change)
        assert _state(pictured) == before


def test_setting_without_a_picture_number_finds_what_was_added_so(pictured, log):
    one = {"card_id": 1, "set_code": "AAA-EN001", "rarity": "Common"}
    _change(pictured, "POST", "/cards", {**one, "quantity": 2})
    _change(pictured, "PATCH", "/cards/1", {**one, "quantity": 3})
    assert _pictures(pictured) == [("AAA-EN001", 1, 3)]
    _change(pictured, "PATCH", "/cards/1", {**one, "quantity": 0})
    assert _pictures(pictured) == []


def _hold(app, *stacks):  # noqa: F811
    """``stacks``: picture number and copies, all of AAA-EN001 Common."""
    app.pm.save_collection(Collection(name="Main", cards=[CollectionCard(card_id=1, name="Card 1", variants=[
        CollectionVariant(variant_id=generate_variant_id(1, "AAA-EN001", "Common", image), set_code="AAA-EN001", rarity="Common", image_id=image,
                          entries=[CollectionEntry(quantity=copies)]) for image, copies in stacks])]), FILE)


@pytest.mark.parametrize("quantity", [0, 1, 9])
@pytest.mark.parametrize("held", [[(1, 3), (5, 2)], [(5, 2), (1, 3)], [(None, 3), (5, 2)]])
def test_setting_without_a_picture_number_never_guesses_between_artworks(pictured, log, held, quantity):
    _hold(pictured, *held)
    before = _state(pictured)
    one = {"card_id": 1, "set_code": "AAA-EN001", "rarity": "Common", "quantity": quantity}
    other = {**one, "op": "add", "quantity": 1, "image_id": 1}
    for method, path, body in (("PATCH", "/cards/1", one), ("POST", "/batch", {"operations": [other, {"op": "set", **one}]})):
        refused = _send(pictured, method, path, body, 409).json()
        assert "variant_id or image_id" in refused["detail"] and all(generate_variant_id(1, "AAA-EN001", "Common", image) in refused["detail"] for image, _ in held)
        assert _state(pictured) == before
    _change(pictured, "PATCH", "/cards/1", {**one, "image_id": 5})
    assert [copies for _, image, copies in _pictures(pictured) if image == 5] == ([quantity] if quantity else [])
    assert [copies for _, image, copies in _pictures(pictured) if image != 5] == [3]


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("apart", [{"storage_location": "Box"}, {"condition": "Good"}, {"language": "DE"}, {"first_edition": True}])
def test_setting_a_number_where_only_one_artwork_lies_means_that_one(pictured, log, apart, batch):
    _hold(pictured, (1, 3), (5, 2))
    collection = pictured.pm.load_collection(FILE)
    collection.storage_definitions.append(StorageDefinition(name="Box"))
    entry = collection.cards[0].variants[1].entries[0]
    for name, value in apart.items():
        setattr(entry, name, value)
    pictured.pm.save_collection(collection, FILE)
    one = {"card_id": 1, "set_code": "AAA-EN001", "rarity": "Common", "quantity": 7, **apart}
    _change(pictured, "POST", "/batch", {"operations": [{"op": "set", **one}]}) if batch else _change(pictured, "PATCH", "/cards/1", one)
    assert _pictures(pictured) == [("AAA-EN001", 1, 3), ("AAA-EN001", 5, 7)]
    # A place where none lies yet: nothing says which artwork.
    before = _state(pictured)
    empty = {**one, "condition": "Poor"}
    refused = _send(pictured, "POST" if batch else "PATCH", "/batch" if batch else "/cards/1", {"operations": [{"op": "set", **empty}]} if batch else empty, 409)
    assert "variant_id or image_id" in refused.json()["detail"] and _state(pictured) == before


def test_an_assistant_that_sets_a_number_names_the_artwork(app_env):  # noqa: F811
    from mcp import Client

    ids = {image: generate_variant_id(1, "LOB-001", "Ultra Rare", image) for image in (1, 777)}
    app_env.pm.save_collection(Collection(name="Main", cards=[CollectionCard(card_id=1, name="Card 1", variants=[
        CollectionVariant(variant_id=ids[image], set_code="LOB-001", rarity="Ultra Rare", image_id=image, entries=[CollectionEntry(quantity=copies)])
        for image, copies in ((1, 3), (777, 2))])]), "main.json")

    def held():
        return {variant.image_id: entry.quantity for variant in app_env.pm.load_collection("main.json").cards[0].variants for entry in variant.entries}

    async def story():
        async with Client(build_server(app_env.api("write"), output_dir="")) as mcp:
            printing = {"card_id": 1, "set_code": "LOB-001", "rarity": "Ultra Rare", "quantity": 0}
            for tool, args in (("collection_set_quantity", printing), ("collection_batch", {"operations": [{"op": "set", **printing}]})):
                refused = await mcp.call_tool(tool, {"collection": "main.json", **args})
                assert refused.is_error and all(one in refused.content[0].text for one in ids.values()), refused
                assert held() == {1: 3, 777: 2}
            done = await mcp.call_tool("collection_set_quantity", {"collection": "main.json", **printing, "quantity": 1, "variant_id": ids[777]})
            assert not done.is_error and held() == {1: 3, 777: 1}

    run(story())


def test_an_unclear_line_of_the_catalog_gives_no_picture_number(app, log, monkeypatch):  # noqa: F811
    lines = [("AAA-EN001", None), ("AAA-EN001", 5), ("BBB-DE001", 5), ("BBB-EN001", 1), ("CCC-EN001", None)]

    async def cards():
        return [ApiCard(id=1, name="Card 1", type="", frameType="", desc="", card_images=[ApiCardImage(id=number, image_url="", image_url_small="") for number in (1, 5)],
                        card_sets=[ApiCardSet(variant_id=generate_variant_id(1, code, "Common", image), set_name="Test Set", set_code=code, set_rarity="Common", image_id=image)
                                   for code, image in lines])]

    monkeypatch.setattr(common, "card_database", cards)
    _save(app)
    for code, language in (("AAA-EN001", "EN"), ("BBB-DE001", "DE"), ("CCC-EN001", "EN")):
        _change(app, "POST", "/cards", {"card_id": 1, "set_code": code, "rarity": "Common", "quantity": 1, "language": language})
    assert dict((code, image) for code, image, _ in _pictures(app)) == {"AAA-EN001": None, "BBB-DE001": None, "CCC-EN001": 1}


def test_a_picture_number_is_only_filled_in_where_it_is_right(pictured, log):
    def add(card, code, **more):
        _change(pictured, "POST", "/cards", {"card_id": card, "set_code": code, "rarity": "Common", "quantity": 1, "not_in_catalog": True, **more})

    add(1, "ZZZ-EN001")  # the catalog has it only with the other artwork
    add(1, "AAA-EN001", image_id=5)
    add(1, "BBB-EN009")  # not in the catalog
    add(2, "AAA-EN002")
    assert _pictures(pictured) == [("AAA-EN001", 5, 1), ("BBB-EN009", 1, 1), ("ZZZ-EN001", 5, 1)]
    assert _pictures(pictured, 2) == [("AAA-EN002", None, 1)]


def test_copies_stored_without_a_picture_number_get_the_next_ones(pictured, log):
    pictured.pm.save_collection(Collection(name="Main", cards=[CollectionCard(card_id=1, name="Card 1", variants=[CollectionVariant(
        variant_id=generate_variant_id(1, "AAA-EN001", "Common"), set_code="AAA-EN001", rarity="Common", entries=[CollectionEntry(quantity=2)])])]), FILE)
    _change(pictured, "POST", "/cards", {"card_id": 1, "set_code": "AAA-EN001", "rarity": "Common", "quantity": 1})
    assert _pictures(pictured) == [("AAA-EN001", None, 3)]


@pytest.mark.parametrize("own, there, sent, joins", [
    (1, None, 1, True), (None, None, 1, True), (None, 1, None, True), (None, 1, 1, True),
    (5, None, 5, False), (5, 1, 5, False), (1, 5, 1, False)])  # 5: another artwork
def test_a_printing_without_a_picture_number_is_the_one_with_the_standard_picture(app, log, monkeypatch, own, there, sent, joins):  # noqa: F811
    """The same stack was in the file twice after a change of language."""
    async def cards():
        return [ApiCard(id=1, name="Card 1", type="", frameType="", desc="", card_images=[
            ApiCardImage(id=number, image_url="", image_url_small="") for number in (1, 5)])]

    monkeypatch.setattr(common, "card_database", cards)
    ids = [generate_variant_id(1, code, "Common", image) for code, image in (("AAA-EN001", own), ("AAA-DE001", there))]
    app.pm.save_collection(Collection(name="Main", storage_definitions=[StorageDefinition(name="Box")], cards=[CollectionCard(card_id=1, name="Card 1", variants=[
        CollectionVariant(variant_id=ids[0], set_code="AAA-EN001", rarity="Common", image_id=own, entries=[_full(quantity=3)]),
        CollectionVariant(variant_id=ids[1], set_code="AAA-DE001", rarity="Common", image_id=there, entries=[_full(quantity=2, language="DE", purchase_price=1.0)])])]), FILE)
    before = _state(app)
    pick = _pick(_full(quantity=3), copies=2, german=True)
    pick["entry"]["variant_id"] = ids[0]
    pick["printing"]["image_id"] = sent
    change = _change(app, "POST", "/batch", {"operations": [pick]})
    german = [(variant, entry) for variant in app.pm.load_collection(FILE).cards[0].variants if variant.set_code == "AAA-DE001" for entry in variant.entries]
    assert sorted(entry.quantity for _, entry in german) == ([4] if joins else [2, 2])
    assert sum(entry_cost(entry).total for _, entry in german) == pytest.approx(2 * 2.5 + 2 * 1.0)
    if joins:
        assert (german[0][0].variant_id, german[0][0].image_id) == (ids[1], there)  # what is there keeps its name
    _undo(app, change)
    assert _state(app) == before


def test_one_line_that_changed_meanwhile_stops_all_of_them(app, log):  # noqa: F811
    one, two = _full(), _full(quantity=2)
    _save(app, (1, {"AAA-EN001": [one]}), (2, {"AAA-EN001": [two]}))
    picks = [_pick(one, german=True), _pick(two, card=2, german=True, copies=1)]
    _change(app, "PATCH", "/entries", {"entry": picks[1]["entry"], "changes": {"quantity": 1}})
    before, changelog = app.pm.collection_revision(FILE), _state(app)
    error = _send(app, "POST", "/batch", {"operations": picks}, 409).json()
    assert error["code"] == "stack_changed" and error["field"] == "operations.1" and "Nothing was changed" in error["detail"]
    assert app.pm.collection_revision(FILE) == before and _state(app) == changelog
    refused = _send(app, "POST", "/batch", {"operations": [picks[0], {**picks[1], "entry": {**picks[1]["entry"], "expected_quantity": 1}, "copies": 2}]}, 400)
    assert "copies must be between 1 and 1" in refused.json()["detail"]
    assert app.pm.collection_revision(FILE) == before


def _worth(app):  # noqa: F811
    """Copies and known cost of every card."""
    copies, cost = Counter(), Counter()
    for card in app.pm.load_collection(FILE).cards:
        for entry in (entry for variant in card.variants for entry in variant.entries):
            copies[card.card_id] += entry.quantity
            cost[card.card_id] += entry_cost(entry).total
    return copies, {card: round(total, 6) for card, total in cost.items()}


def test_any_mix_keeps_every_copy_and_its_cost_and_one_undo_brings_all_back(app, log):  # noqa: F811
    chance = random.Random(726)
    for _ in range(40):
        cards = []
        for number in (1, 2):
            printings = {}
            for code, language in (("AAA-EN001", "EN"), ("AAA-DE001", "DE")):
                kinds = [(c, f, s) for c in ("Near Mint", "Good", "Played") for f in (False, True) for s in (None, "Box", "Blue")]
                printings[code] = [CollectionEntry(
                    quantity=chance.randint(1, 4), language=language, condition=condition, first_edition=first, storage_location=place,
                    purchase_price=chance.choice([None, 1.25, 3.1]), purchase_date=chance.choice([None, "2026-01-02", "2026-05-06"]),
                    scanned_at=chance.choice([None, "2026-02-03T04:05:06Z"])) for condition, first, place in chance.sample(kinds, chance.randint(1, 7))]
            cards.append((number, printings))
        _save(app, *cards)
        before, worth = _state(app), _worth(app)
        wanted = {name: value for name, value in (("condition", "Good"), ("first_edition", True)) if chance.random() < .6}
        to_german = not wanted or chance.random() < .5
        picks = []
        for number, printings in cards:
            for code, entries in printings.items():
                for entry in chance.sample(entries, chance.randint(1, len(entries))):
                    changes = {name: value for name, value in wanted.items() if getattr(entry, name) != value}
                    german = to_german and entry.language != "DE"
                    if changes or german:
                        picks.append(_pick(entry, card=number, code=code, german=german, copies=chance.choice([None, chance.randint(1, entry.quantity)]), **changes))
        if not picks:
            continue
        change = _change(app, "POST", "/batch", {"operations": picks})
        assert _worth(app) == worth
        _undo(app, change)
        assert _state(app) == before
