"""Corrections by hand whose codes cross: a code means the printing that shows it, and nothing is guessed (#687)."""

import asyncio
import json

import pytest

import src.services.ygo_api as ygo_api
from src.core.models import ApiCardSet, Collection, CollectionCard, CollectionEntry, CollectionVariant, StorageDefinition
from src.core.utils import generate_variant_id
from src.services import printing_names
from src.services.collection_editor import CollectionEditor
from tests.api_coverage_helpers import client, env, make_card  # noqa: F401 (fixtures)

RARITY = "Ultra Rare"
URL = "/api/v1/collections/main.json"


def vid(code):
    return generate_variant_id(1, code, RARITY, 1001)


A, B = vid("ALP-EN001"), vid("ALP-EN002")  # ids are made of the codes the printings had first


class World:
    def __init__(self, env, folder, monkeypatch):
        self.env, self.folder = env, folder
        self.card = make_card(1, "Test Dragon")
        monkeypatch.setattr(ygo_api, "DB_DIR", str(folder))

        async def cards(language="en"):
            return [self.card]

        from src.api import common

        monkeypatch.setattr(common.ygo_service, "load_card_database", cards)
        monkeypatch.setattr(common.ygo_service, "get_card", lambda card_id, language="en": self.card if card_id == 1 else None)
        monkeypatch.setattr(common.ygo_service, "_cards_cache", {})

    def correct(self, a="ALP-EN001", b="ALP-EN002"):
        """The catalog as it is after the printings A and B got these codes."""
        ops = {one: {"op": "edit", "match": {"set_code": was, "set_rarity": RARITY, "card_image_id": 1001, "set_name": "Alpha"}, "data": {"set_code": now}}
               for one, was, now in ((A, "ALP-EN001", a), (B, "ALP-EN002", b)) if was != now}
        self.folder.mkdir(exist_ok=True)
        for kept in self.folder.glob("overlay.*"):
            kept.unlink()
        (self.folder / "overlay.json").write_text(json.dumps({"schema_version": 1, "languages": {"en": {"cards": {"1": {"variants": ops}}}}}))
        self.card.card_sets = [ApiCardSet(variant_id=one, set_name="Alpha", set_code=code, set_rarity=RARITY, card_image_id=1001)
                               for one, code in ((A, a), (B, b))]

    def own(self, *stacks):
        variants = [CollectionVariant(variant_id=one, set_code=code, rarity=RARITY, image_id=1001,
                                      entries=[CollectionEntry(condition="Near Mint", language="EN", quantity=quantity)]) for one, code, quantity in stacks]
        self.env.pm.save_collection(Collection(name="Main", storage_definitions=[StorageDefinition(name="Box B"), StorageDefinition(name="Binder A")],
                                               cards=[CollectionCard(card_id=1, name="Test Dragon", variants=variants)]), "main.json")

    def held(self):
        """Copies by printing, whatever their condition and place."""
        cards = self.env.pm.load_collection("main.json").cards
        found = {}
        for variant in (v for card in cards for v in card.variants):
            name = {A: "A", B: "B"}.get(variant.variant_id, variant.variant_id)
            found[name] = found.get(name, 0) + variant.total_quantity
        assert len({v.variant_id for card in cards for v in card.variants}) == sum(len(card.variants) for card in cards), "one id twice"
        return found


@pytest.fixture
def world(env, tmp_path, monkeypatch):  # noqa: F811
    return World(env, tmp_path / "db", monkeypatch)


@pytest.fixture
def crossed(world):
    world.correct(a="ALP-EN002", b="ALP-EN001")
    world.own((A, "ALP-EN001", 2), (B, "ALP-EN002", 3))
    return world


def ref(code):
    return {"card_id": 1, "set_code": code, "rarity": RARITY}


def ok(response):
    assert response.status_code < 300, response.text
    return response


def batch(client, *operations):  # noqa: F811
    return client.post(f"{URL}/batch", json={"operations": list(operations)})


@pytest.mark.parametrize("change, expected", [
    (lambda c: c.post(f"{URL}/cards", json={**ref("ALP-EN002"), "quantity": 1}), {"A": 3, "B": 3}),
    (lambda c: c.post(f"{URL}/cards", json={**ref("ALP-EN002"), "quantity": 1, "image_id": 1001}), {"A": 3, "B": 3}),
    (lambda c: c.patch(f"{URL}/cards/1", json={**ref("ALP-EN002"), "quantity": 7}), {"A": 7, "B": 3}),
    (lambda c: c.delete(f"{URL}/cards/1", params={"set_code": "ALP-EN002", "rarity": RARITY}), {"B": 3}),
    (lambda c: c.delete(f"{URL}/cards/1", params={"set_code": "ALP-EN002"}), {"B": 3}),
    (lambda c: c.post(f"{URL}/entries/move", json={"entry": ref("ALP-EN002"), "to_storage": "Box B", "quantity": 2}), {"A": 2, "B": 3}),
    (lambda c: c.patch(f"{URL}/entries", json={"entry": ref("ALP-EN001"), "changes": {"quantity": 1}}), {"A": 2, "B": 1}),
    (lambda c: c.patch(f"{URL}/entries", json={"entry": ref("ALP-EN001"), "changes": {}, "printing": {"set_code": "ALP-EN002", "rarity": RARITY}, "copies": 1}), {"A": 3, "B": 2}),
    (lambda c: batch(c, {"op": "add", **ref("ALP-EN002"), "quantity": 1, "expected_quantity": 2}), {"A": 3, "B": 3}),
    (lambda c: batch(c, {"op": "set", **ref("ALP-EN001"), "quantity": 1, "expected_quantity": 3}), {"A": 2, "B": 1}),
    (lambda c: batch(c, {"op": "remove", "entry": ref("ALP-EN002"), "quantity": 2}), {"B": 3}),
], ids=["add", "add-with-picture", "set", "delete", "delete-by-code-alone", "move", "edit", "change-printing", "batch-add", "batch-set", "batch-remove"])
def test_crossing_codes_reach_the_printing_that_shows_them(client, crossed, change, expected):  # noqa: F811
    ok(change(client))
    assert crossed.held() == expected


def test_a_scan_or_an_import_by_a_crossed_code_joins_the_printing_that_shows_it(crossed):
    collection = crossed.env.pm.load_collection("main.json")
    CollectionEditor.apply_change(collection, crossed.card, "ALP-EN002", RARITY, "EN", 1, "Near Mint", False, image_id=1001, mode="ADD")
    CollectionEditor.apply_change(collection, crossed.card, "ALP-EN001", RARITY, "EN", 1, "Near Mint", False, mode="ADD")
    assert [(v.variant_id, v.total_quantity) for v in collection.cards[0].variants] == [(A, 3), (B, 4)]


def test_a_chain_of_corrections(client, world):  # noqa: F811
    """A to 009, then B to 001: who shows 001 is B, although A still stores it."""
    world.correct(a="ALP-EN009", b="ALP-EN001")
    world.own((A, "ALP-EN001", 2), (B, "ALP-EN002", 3))
    ok(client.post(f"{URL}/cards", json={**ref("ALP-EN001"), "quantity": 1}))
    ok(client.post(f"{URL}/cards", json={**ref("ALP-EN009"), "quantity": 2}))
    assert world.held() == {"A": 4, "B": 4}
    ok(client.post(f"{URL}/entries/move", json={"entry": ref("ALP-EN002"), "to_storage": "Box B", "quantity": 1}))  # only B stores it
    ok(client.delete(f"{URL}/cards/1", params={"set_code": "ALP-EN001"}))
    assert world.held() == {"A": 4}


def test_a_code_of_a_printing_that_is_not_owned_makes_its_stack(client, world):  # noqa: F811
    world.correct(a="ALP-EN002", b="ALP-EN001")
    world.own((B, "ALP-EN002", 3))
    ok(client.post(f"{URL}/cards", json={**ref("ALP-EN002"), "quantity": 1}))
    assert world.held() == {"A": 1, "B": 3}


@pytest.mark.parametrize("change", [
    lambda c: c.post(f"{URL}/cards", json={**ref("ALP-EN002"), "quantity": 1}),
    lambda c: c.patch(f"{URL}/cards/1", json={**ref("ALP-EN002"), "quantity": 7}),
    lambda c: c.delete(f"{URL}/cards/1", params={"set_code": "ALP-EN002"}),
    lambda c: c.post(f"{URL}/entries/move", json={"entry": ref("ALP-EN002"), "to_storage": "Box B", "quantity": 1}),
    lambda c: c.patch(f"{URL}/entries", json={"entry": ref("ALP-EN002"), "changes": {"condition": "Played"}}),
    lambda c: batch(c, {"op": "set", **ref("ALP-EN002"), "quantity": 1, "expected_quantity": 3}),
], ids=["add", "set", "delete", "move", "edit", "batch"])
def test_two_printings_that_show_one_code_are_named_and_nothing_changes(client, world, change):  # noqa: F811
    world.correct(a="ALP-EN002")  # B is EN002 already
    world.own((A, "ALP-EN001", 2), (B, "ALP-EN002", 3))
    before = (world.env.tmp / "collections" / "main.json").read_bytes()
    refused = change(client)
    assert refused.status_code in (400, 409) and A in refused.text and B in refused.text, refused.text
    assert (world.env.tmp / "collections" / "main.json").read_bytes() == before


def test_a_variant_id_always_decides(client, world):  # noqa: F811
    world.correct(a="ALP-EN002")
    world.own((A, "ALP-EN001", 2), (B, "ALP-EN002", 3))
    ok(client.post(f"{URL}/cards", json={**ref("ALP-EN002"), "quantity": 1, "variant_id": A}))
    ok(client.delete(f"{URL}/cards/1", params={"set_code": "ALP-EN002", "variant_id": B}))
    assert world.held() == {"A": 3}


def test_a_set_renamed_twice_names_what_was_added_in_between(world):
    world.correct()
    rules = [{"op": "rename", "old": old, "new": new, "at": "2026-01-01T00:00:00Z"} for old, new in (("ALP", "ALX"), ("ALX", "ALY"))]
    for kept in world.folder.glob("overlay.*"):
        kept.unlink()
    (world.folder / "overlay.json").write_text(json.dumps({"schema_version": 1, "languages": {"en": {"set_rules": rules}}}))
    for stored in ("ALP-EN001", "ALX-EN001", "ALY-EN001"):
        assert printing_names.shown(1, A, stored, RARITY, 1001) == ("ALY-EN001", RARITY), stored
