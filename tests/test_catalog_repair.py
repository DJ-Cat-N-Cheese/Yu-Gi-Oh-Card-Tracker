"""The repair of entries that are already wrong: what is certain, what is asked, that nothing owned is lost, undo."""

import gzip
import io
import json
import os
import random
import re
import shutil
import threading
import time
import uuid
import zipfile
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import src.services.catalog_updates as cu
import src.services.ygo_api as ygo_api
from src.api import common, routes_collections, routes_updates
from src.api.auth import get_principal
from src.core.audit import audit
from src.core.changelog_manager import ChangelogManager
from src.core.models import Collection, CollectionVariant
from src.core.persistence import PersistenceManager
from src.core.process_lock import catalog_lock_file, one_turn
from src.core.utils import generate_variant_id
from src.services import backup_service, catalog_faults, catalog_migration, catalog_repair
from src.services.catalog_faults import ASK, FINE, FIX, UNKNOWN, Lists, judge, judge_field
from src.services.catalog_printings import region_of
from src.services.catalog_repair import CatalogRepair, RepairRefused, totals
from src.services.ledger.service import ConflictError
from src.services.operations import Operations
from src.services.sources import Unreadable
from src.services.yugipedia_sets import Row
from tests.test_catalog_auto import _add as _add_printing
from tests.test_catalog_auto import _changed, _codes, _restore_rows, _shop, env  # noqa: F401 (fixtures)
from tests.test_catalog_base import run

CARD = "First Dragon"
# Beside the good copy of the own changes: its former versions by time, and its place in the history of this device.
NOTES = re.compile(r"overlay\.last-good(-[0-9-]{22}|\.info)\.json")


def _lists(env, *rows):  # noqa: F811
    """Set lists: (code, region, rarities[, card])."""
    data = [Row(code, more[0] if more else CARD, tuple(rarities), None, False, "Gamma", region, "2003-01-01")
            for code, region, rarities, *more in rows]
    cu.yugipedia_sets.printings = lambda _: data
    env.lists = getattr(env, "lists", 0) + 1
    cu.write_json(env.store.path("lists"), {"changed_at": str(env.lists)})


def _regions(numbers, rarities=("Super Rare",), regions=("EN", "DE", "FR")):
    return [(f"GAM-{region}{n:03}", region, list(rarities)) for n in numbers for region in regions]


def _stack(code, rarity, copies=1, card=1, image=1, vid=None, **more):
    entry = {"condition": "Near Mint", "language": "DE", "first_edition": True, "quantity": copies, "storage_location": "Box",
             "storage_position": None, "purchase_price": 1.5, "purchase_date": "2024-01-02", "scanned_at": "2025-01-01T00:00:00Z", **more}
    return card, {"variant_id": vid or generate_variant_id(card, code, rarity, image), "set_code": code, "rarity": rarity,
                  "image_id": image, "entries": [entry]}


@pytest.fixture
def world(env):  # noqa: F811
    folder = env.tmp / "data" / "collections"
    folder.mkdir(parents=True)
    env.persistence = PersistenceManager(str(folder))
    env.operations = Operations(str(env.tmp / "data" / "operations"), store=env.persistence,
                                changelog=ChangelogManager(str(env.tmp / "data" / "changelogs")))
    env.updates.repair = env.repair = CatalogRepair(env.updates, env.persistence, env.operations)

    def own(*stacks, name="Main.json"):
        cards = {}
        for card, variant in stacks:
            mine = cards.setdefault(card, {"card_id": card, "name": CARD, "variants": []})["variants"]
            same = next((v for v in mine if v["variant_id"] == variant["variant_id"]), None)
            same["entries"].extend(variant["entries"]) if same else mine.append(variant)
        with open(folder / name, "w", encoding="utf-8") as handle:  # as an older version wrote it: other layout, fields missing
            json.dump({"name": "Main", "cards": list(cards.values()), "storage_definitions": [{"name": "Box"}]}, handle)

    def owned(name="Main.json"):
        return {(v.set_code, v.rarity, e.quantity) for c in env.persistence.load_collection(name).cards for v in c.variants for e in v.entries}

    env.own, env.owned = own, owned
    env.files = lambda: {str(p.relative_to(env.tmp)): p.read_bytes() for p in env.tmp.rglob("*") if p.is_file()
                         and p.parts[len(env.tmp.parts)] in ("data", "db") and "collections" in p.parts + ("collections",) and
                         (p.parent.name == "collections" or p.name.startswith(("card_db", "overlay"))) and not p.name.endswith(".lock")
                         and not NOTES.fullmatch(p.name)}
    env.topics = lambda: {g["topic"]: [q["current"] for q in g["entries"]] for g in env.repair.status()["groups"]}
    return env


def _overlay(env, card_id, **entry):  # noqa: F811
    run(env.service._record_overlay("en", lambda doc: doc["cards"].update({str(card_id): entry})))
    env.service._cards_cache.clear()


def _add(code, rarity="Super Rare", image=1, **more):
    return {"op": "add", "data": {"set_name": "Gamma", "set_code": code, "set_rarity": rarity, "card_image_id": image}, **more}


def _printings(env, card_id=1):  # noqa: F811
    return {(s.set_code, s.set_rarity): s.variant_id for s in run(env.service.load_card_database("en"))[card_id - 1].card_sets}


# decisions ---------------------------------------------------------------------


class _Fixed:
    def __init__(self, codes):
        self.codes = codes

    def prefix(self, prefix):
        return self.codes if prefix == "GAM" else {}


def _known(*rows):
    return Lists(_Fixed({code: {"card_id": card, "region": region, "rarities": {
        r: {"sources": {"yugipedia": "x"}, "sets": ["Gamma"]} for r in rarities}} for code, region, rarities, card in rows}))


def _set(numbers, regions=("EN", "DE"), rarities=("Rare",)):
    return [(f"GAM-{region}{n:03}", region, rarities, n) for n in numbers for region in regions]


@pytest.mark.parametrize("code, more, languages, state", [
    ("GAM-G002", [], {"DE"}, FIX),
    ("GAM-G002", [], {"EN"}, FIX),  # the copy is English: its list has the card too, but not under the German code
    ("GAM-G002", [], {"DE", "EN"}, ASK),
    ("GAM-G002", [("GAM-G003", "DE", ("Rare",), 3)], {"DE"}, UNKNOWN),  # an early set that really printed G: both can be real
    ("GAM-G002", [("GAM-DEG2", "DE", ("Rare",), 2)], {"DE"}, ASK),  # a lost E as well as a lost DE leads to G
    ("GAM-G002", [("GAM-EN004", "EN", ("Rare",), 4)], {"DE"}, ASK),  # the German list lacks a card
    ("GAM-DE012", [("GAM-G012", "DE", ("Rare",), 1)], {"DE"}, UNKNOWN),
    ("GAM-DE012", [("GAM-G012", "DE", ("Rare",), 2)], {"DE"}, UNKNOWN),  # the new form, where the list only knows the old one: both can be real
    ("GAM-SE2", [], {"EN"}, UNKNOWN), ("GAM-E002", [], {"EN"}, UNKNOWN),  # Special Edition, European English: can be right
    ("GAM-IN002", [], {"EN"}, FIX),  # no region at all
    ("GAM-GEN002", [], {"DE"}, FIX),
    ("GAM-DE002", [], {"DE"}, FINE),
    ("GAM-G007", [], {"DE"}, UNKNOWN),
    ("OTH-G002", [], {"DE"}, UNKNOWN),
])
def test_a_wrong_region_letter_is_certain_only_under_all_conditions(code, more, languages, state):
    verdict = judge(_known(*_set((1, 2, 3)), *more), 2, code, "Rare", languages)
    assert verdict.state == state
    if state == FIX:
        assert verdict.targets == (("GAM-DE002" if languages == {"DE"} else "GAM-EN002", "Rare"),)


@pytest.mark.parametrize("rarity, listed, state, topic", [
    ("New", ("Rare",), FIX, "no_rarity"), ("New", ("Rare", "Ultra Rare"), ASK, "no_rarity"), ("2", ("Rare",), FIX, "no_rarity"),
    ("Starfoil", ("Starfoil Rare",), FIX, "spelling"), ("Cr", ("Collector's Rare",), FIX, "spelling"),
    ("Common", ("Short Print",), FINE, "stock"), ("Secret Rare", ("Prismatic Secret Rare",), ASK, "secret"),
    ("Gold Rare", ("Ghost Rare",), ASK, "rarity"), ("Rare", ("Rare", "Ultra Rare"), FINE, ""), ("Glitter Rare", ("Rare",), UNKNOWN, ""),
])
def test_a_rarity_that_only_one_list_contradicts_is_not_replaced(rarity, listed, state, topic):
    verdict = judge(_known(*_set((1, 2), rarities=listed)), 1, "GAM-DE001", rarity, {"DE"})
    assert (verdict.state, verdict.topic) == (state, topic)
    assert state != ASK or {r for _, r in verdict.targets} == set(listed)


@pytest.mark.parametrize("rarity, forms, targets", [
    ("Gold Rare", {"DE": ("Ultra Rare",), "DEG": ("Gold Rare",), "DES": ("Secret Rare",)}, {"GAM-DEG002"}),  # one form has it
    ("Ultra Rare", {"DE": ("Ultra Rare",), "DEG": ("Gold Rare", "Ultra Rare")}, {"GAM-DE002", "GAM-DEG002"}),  # two have it
    ("Rare", {"DE": ("Ultra Rare",), "DEG": ("Gold Rare",)}, {"GAM-DE002", "GAM-DEG002"}),  # none has it
    ("New", {"DE": ("Ultra Rare",)}, {"GAM-DE002"}),  # the rarity says nothing itself
    ("Ultra", {"DE": ("Ultra Rare",)}, {"GAM-DE002"}),  # it would be corrected in the same repair
])
def test_the_rarity_tells_which_form_of_a_code_it_is(rarity, forms, targets):
    rows = [(f"GAM-{form}{n:03}", "DE", rarities, n) for n in (1, 2, 3) for form, rarities in forms.items()]
    rows += [(f"GAM-EN{form[2:]}{n:03}", "EN", rarities, n) for n in (1, 2, 3) for form, rarities in forms.items()]
    verdict = judge(_known(*rows), 2, "GAM-G002", rarity, {"DE"})
    assert {code for code, _ in verdict.targets} == targets
    assert verdict.state == (FIX if rarity == "Gold Rare" else ASK)


@pytest.mark.parametrize("more, state", [
    ([], FIX),  # the German list lacks cards, but the English one has all, and this one once
    ([("GAM-ENS002", "EN", ("Rare",), 2)], ASK),  # twice in the set: which one is it?
    ([("GAM-DE009", "DE", ("Rare",), 9)], ASK),  # there are codes without a letter for the deck
])
def test_a_lost_letter_of_the_deck_needs_the_whole_english_list(more, state):
    rows = [(f"GAM-EN{deck}{n:03}", "EN", ("Rare",), n + 10 * (deck == "S")) for n in (1, 2, 3) for deck in "IS"]
    rows = [row for row in rows if row[0] not in {code for code, *_ in more}]
    verdict = judge(_known(*rows, ("GAM-DEI002", "DE", ("Rare",), 2), *more), 2, "GAM-DE002", "Rare", {"DE"})
    assert (verdict.state, verdict.targets) == (state, (("GAM-DEI002", "Rare"),))


def _voices(**rarities):
    """One code, English and German: rarity -> sources."""
    def item(region, found):
        return {"card_id": 1, "region": region, "name": CARD, "rarities": {r: {"sources": {s: "x" for s in sources}, "sets": ["Gamma"]}
                                                                          for r, sources in found.items()}}

    return Lists(_Fixed({f"GAM-{region}001": item(region, found) for region, found in rarities.items()}))


YP, YGO, BOTH = ("yugipedia",), ("ygoprodeck",), ("yugipedia", "ygoprodeck")


@pytest.mark.parametrize("lists, code, rarity, state", [
    ({"EN": {"Prismatic Secret Rare": BOTH}}, "GAM-EN001", "Secret Rare", FIX),
    ({"EN": {"Prismatic Secret Rare": YP}}, "GAM-EN001", "Secret Rare", ASK),
    ({"EN": {"Prismatic Secret Rare": BOTH, "Ultra Rare": BOTH}}, "GAM-EN001", "Secret Rare", ASK),  # two are possible
    ({"EN": {"Prismatic Secret Rare": BOTH}, "DE": {"Prismatic Secret Rare": YP}}, "GAM-DE001", "Secret Rare", FIX),
    ({"EN": {"Prismatic Secret Rare": YP}, "DE": {"Prismatic Secret Rare": YP}}, "GAM-DE001", "Secret Rare", ASK),
    ({"EN": {"Prismatic Secret Rare": BOTH, "Secret Rare": BOTH}, "DE": {"Prismatic Secret Rare": YP}}, "GAM-DE001", "Secret Rare", ASK),
    ({"EN": {"Short Print": YP, "Ultra Rare": YP}}, "GAM-EN001", "Common", ASK),
    ({"EN": {"Secret Rare": YGO, "Ultra Rare": YP}}, "GAM-EN001", "Secret Rare", FINE),  # one against one
])
def test_when_another_rarity_is_certain(lists, code, rarity, state):
    assert judge(_voices(**lists), 1, code, rarity, {"DE"}).state == state


def _words(marks=(), **says):
    """``GAM-DE001`` as ``DE={"yugipedia": "Common"}``. ``marks``: the lists that have a short print elsewhere in the set."""
    def item(card, region, found):
        by_name = {}
        for source, names in found.items():
            for name in names.split("/"):
                by_name.setdefault(name, {"sources": {}, "sets": ["Gamma"]})["sources"][source] = "x"
        return {"card_id": card, "region": region_of(f"GAM-{region}1"), "rarities": by_name}

    codes = {f"GAM-{region}001": item(1, region, found) for region, found in says.items()}
    codes.update({f"GAM-{region}009": item(9, region, {source: "Short Print" for source in found if (region, source) in marks})
                  for region, found in says.items()})
    return Lists(_Fixed(codes))


C, S = "Common", "Short Print"
EVERY = [(region, source) for region in ("", "E", "EN", "G", "DE") for source in ("yugipedia", "ygoprodeck")]


@pytest.mark.parametrize("says, marks, code, rarity, to", [
    ({"DE": {"yugipedia": S}, "EN": {"yugipedia": S, "ygoprodeck": S}}, [], "GAM-DE001", C, S),  # all three lists agree
    ({"DE": {"yugipedia": C}, "EN": {"yugipedia": C, "ygoprodeck": C}}, EVERY, "GAM-DE001", S, C),
    ({"DE": {"yugipedia": C}, "EN": {"yugipedia": C, "ygoprodeck": C}}, EVERY[4:5], "GAM-DE001", S, None),  # one marks some, the others none
    ({"G": {"yugipedia": C}, "": {"yugipedia": C, "ygoprodeck": S}}, [], "GAM-G001", S, None),  # as in old sets
    ({"G": {"yugipedia": C}, "": {"yugipedia": C, "ygoprodeck": S}}, EVERY, "GAM-G001", S, None),  # they differ
    ({"DE": {"yugipedia": C}, "EN": {"yugipedia": f"{C}/{S}", "ygoprodeck": f"{C}/{S}"}}, EVERY, "GAM-DE001", S, None),  # both words
    ({"DE": {"yugipedia": C}, "E": {"ygoprodeck": S}, "EN": {"yugipedia": C, "ygoprodeck": C}}, EVERY, "GAM-DE001", S, None),
    ({"G": {"yugipedia": C}}, EVERY, "GAM-G001", S, None),  # only one speaks
    ({"DE": {"yugipedia": S}, "EN": {"yugipedia": S}}, [], "GAM-DE001", C, None),  # twice the same source
    ({"EN": {"yugipedia": S, "ygoprodeck": S}}, [], "GAM-EN001", C, S),
    ({"EN": {"yugipedia": C, "ygoprodeck": S}}, [], "GAM-EN001", "Super Short Print", None),
])
def test_common_and_short_print_need_every_list_that_marks_short_prints(says, marks, code, rarity, to):
    verdict = judge(_words(marks, **says), 1, code, rarity, {"DE"})
    assert (verdict.state, verdict.targets) == ((FIX, ((code, to),)) if to else (FINE, ()))


def test_the_english_code_of_another_card_or_deck_says_nothing_about_short_prints():
    lists = _words(DE={"yugipedia": S}, EN={"yugipedia": S, "ygoprodeck": S})
    codes = lists.of("GAM")
    codes["GAM-EN001"]["card_id"] = 2
    assert judge(lists, 1, "GAM-DE001", C, {"DE"}).state == FINE
    codes["GAM-ENI001"] = {**codes.pop("GAM-EN001"), "card_id": 1}
    assert judge(lists, 1, "GAM-DE001", C, {"DE"}).state == FINE
    codes["GAM-DEI001"] = codes.pop("GAM-DE001")
    assert judge(lists, 1, "GAM-DEI001", C, {"DE"}).targets == (("GAM-DEI001", S),)


@pytest.mark.parametrize("source, region", [("yugipedia", "DE"), ("yugipedia", "EN"), ("ygoprodeck", "EN")])
@pytest.mark.parametrize("before", [C, S])
def test_one_list_that_changes_and_comes_back_does_not_turn_a_copy(source, region, before):
    """Each list alone, with short prints marked elsewhere or not."""
    for marks in (EVERY, []):
        for mine in (C, S):
            seen = []
            for word in (before, S if before == C else C) * 2 + (before,):
                says = {"DE": {"yugipedia": before}, "EN": {"yugipedia": before, "ygoprodeck": before}}
                says[region][source] = word
                verdict = judge(_words(marks, **says), 1, "GAM-DE001", mine, {"DE"})
                assert verdict.state in (FINE, FIX)
                mine = verdict.targets[0][1] if verdict.state == FIX else mine
                seen.append(mine)
            assert len(set(seen)) == 1


def test_a_short_print_that_one_german_list_calls_common_stays_in_the_collection(world):  # noqa: F811
    world.web.cards["en"] = _changed(c1=_add_printing("Gamma", "GAM-EN050", "Short Print"))
    _lists(world, ("GAM-DE050", "DE", ["Common"]))
    world.own(_stack("GAM-DE050", "Short Print", 2))
    for _ in range(2):
        world.go()
        assert world.owned() == {("GAM-DE050", "Short Print", 2)} and world.topics() == {}


def test_a_shop_makes_a_slip_of_one_source_certain_and_can_be_right_alone():
    lists = _voices(EN={"Secret Rare": YGO, "Ultra Rare": YP})
    item = lists.of("GAM")["GAM-EN001"]
    item["shop"] = {"tcgplayer": ["Ultra Rare"], "whole": True}
    assert judge(lists, 1, "GAM-EN001", "Secret Rare", {"EN"}).targets == (("GAM-EN001", "Ultra Rare"),)
    item["shop"] = {"tcgplayer": ["Ultra Rare"], "whole": False}
    assert judge(lists, 1, "GAM-EN001", "Secret Rare", {"EN"}).state == FINE
    item["shop"] = {"tcgplayer": ["Ultra Rare", "Gold Rare"], "whole": True}
    assert judge(lists, 1, "GAM-EN001", "Gold Rare", {"EN"}).state == FINE
    item["rarities"] = {"Secret Rare": {"sources": {"ygoprodeck": "x"}, "sets": ["Gamma"], "gone": True}, "Ultra Rare": item["rarities"]["Ultra Rare"]}
    item["shop"] = {"tcgplayer": ["Ultra Rare"], "whole": True}
    assert judge(lists, 1, "GAM-EN001", "New", {"EN"}).targets == (("GAM-EN001", "Ultra Rare"),)


def test_a_short_form_needs_the_list():
    assert catalog_faults.right_name("Cr", set(), {"Collector's Rare"}) is None
    assert catalog_faults.right_name("PLatinum Secret Rare", set(), {"Platinum Secret Rare"}) == "Platinum Secret Rare"


@pytest.mark.parametrize("name, mine, theirs, said, state", [
    ("level", 3, {"level": None, "linkval": 3}, {"link": True, "linkval": 3}, FIX),
    ("level", 4, {"level": None, "linkval": 3}, {"link": True, "linkval": 3}, FINE),
    ("type", "Effect Monster", {"type": "XYZ Monster", "frameType": "xyz"}, {"kind": "monster", "types": ["Dragon", "Xyz", "Effect"]}, FIX),
    ("type", "Effect Monster", {"type": "XYZ Monster", "frameType": "xyz"}, {"kind": "monster", "types": ["Dragon", "Synchro"]}, FINE),
    ("type", "My Monster", {"type": "XYZ Monster", "frameType": "xyz"}, {"kind": "monster", "types": ["Dragon", "Xyz"]}, FINE),
    ("name", "Old", {"name": "New name"}, {"names": {"en": "New name"}}, FIX),
    ("name", "Old", {"name": "New name"}, {"names": {"en": "Old"}}, FINE),
    ("race", "Fiend", {"race": "Dragon"}, {"race": "Dragon"}, FIX),
    ("desc", "Mine.", {"desc": "Theirs."}, {"desc": "Something else."}, FINE),
])
def test_a_local_value_is_certain_only_with_the_mark_of_the_old_import(name, mine, theirs, said, state):
    assert judge_field(name, mine, theirs, said, "en", True).state == state
    assert judge_field(name, mine, theirs, None, "en", True).state == FINE  # nobody confirms it
    if name in ("name", "race"):
        assert judge_field(name, mine, theirs, said, "en").state == FINE  # the owner typed it


# the whole way -------------------------------------------------------------------


def _faulty(world):
    """One of each kind."""
    _lists(world, *_regions((50, 51, 52)), ("GAM-DE053", "DE", ["Ultra Rare"]), ("GAM-EN053", "EN", ["Ultra Rare"]), ("GAM-FR053", "FR", ["Ultra Rare"]),
           ("GAM-DE054", "DE", ["Gold Rare"]), ("GAM-EN054", "EN", ["Gold Rare"]), ("GAM-FR054", "FR", ["Gold Rare"]))
    _overlay(world, 1, variants={"scanned": _add("GAM-G050", origin="scan"), "mine": _add("GAM-X999", "Common")})
    world.own(_stack("GAM-G050", "Super Rare", 2, storage_position="P1"), _stack("GAM-G050", "Super Rare", 1, storage_location=None),
              _stack("GAM-DE050", "Super Rare", 3), _stack("GAM-DE053", "New", 4), _stack("GAM-DE054", "Common", 5),
              _stack("GAM-DE051", "Super Rare", 1, vid="old-1"), _stack("GAM-DE051", "Super Rare", 1, vid="old-2", storage_location="Other"),
              _stack("GAM-X999", "Common", 1))


def test_what_is_certain_is_corrected_and_the_rest_is_asked(world):
    _faulty(world)
    before = totals(world.persistence.load_collection("Main.json"))
    result = world.go()
    assert world.owned() == {("GAM-DE050", "Super Rare", 2), ("GAM-DE050", "Super Rare", 1), ("GAM-DE050", "Super Rare", 3),
                             ("GAM-DE053", "Ultra Rare", 4), ("GAM-DE054", "Common", 5), ("GAM-DE051", "Super Rare", 1), ("GAM-X999", "Common", 1)}
    collection = world.persistence.load_collection("Main.json")
    assert totals(collection) == before
    assert all((e.purchase_price, e.purchase_date, e.scanned_at) == (1.5, "2024-01-02", "2025-01-01T00:00:00Z")
               for c in collection.cards for v in c.variants for e in v.entries)
    assert world.topics() == {"rarity": [{"set_code": "GAM-DE054", "rarity": "Common"}]} and result["repair"]["questions"] == 1
    shown = _printings(world)
    assert ("GAM-G050", "Super Rare") not in shown and ("GAM-X999", "Common") in shown
    owned = {v.variant_id: (v.set_code, v.rarity) for c in collection.cards for v in c.variants}
    assert all(shown[place] == vid for vid, place in owned.items() if place != ("GAM-DE054", "Common"))
    ops = world.service.overlay.load()["languages"]["en"]["cards"]["1"]["variants"]
    assert {(o["data"]["set_code"], o.get("origin")) for o in ops.values()} == {("GAM-DE050", "repair"), ("GAM-X999", None)}
    group = {x["correlation_id"] for x in audit.iter_entries() if "repair" in (x.get("operation") or "").lower()}
    assert len(group) == 1


def test_a_second_run_changes_nothing(world):
    _faulty(world)
    world.go()
    files = world.files()
    assert world.go()["repair"]["corrected"] == 0 and world.files() == files
    cu.write_json(world.store.path("repair"), {**world.repair.state(), "stamp": None})
    assert run(world.repair.run(["en"]))["corrected"] == 0 and world.files() == files


def test_a_correction_waits_while_the_own_changes_are_damaged_and_stops_no_update(world):
    _faulty(world)
    path = ygo_api.overlay_path()
    whole = open(path, "rb").read() if os.path.exists(path) else b""
    with open(path, "wb") as handle:
        handle.write(b"{cut")
    owned = world.owned()
    assert world.go()["repair"]["corrected"] == 0 and world.owned() == owned and open(path, "rb").read() == b"{cut"
    run(world.service.use_good_overlay()) if whole else os.remove(path)
    assert world.go()["repair"]["corrected"] > 0


def test_two_devices_write_the_same_files(world, monkeypatch):
    """The folder can be shared between devices. Both start from the same state and get the same bytes."""
    _faulty(world)
    _update_only(world, monkeypatch)
    start, found = world.files(), []
    for device in (1, 2):
        for name, body in start.items():
            (world.tmp / name).write_bytes(body)
        world.service._cards_cache.clear()
        repair = CatalogRepair(world.updates, world.persistence, world.operations)
        cu.write_json(world.store.path("repair"), {})
        assert run(repair.run(["en"]))["corrected"]
        found.append(world.files())
    assert found[0] == found[1] != start


def _update_only(world, monkeypatch):
    """The daily update without the repair: the state that the repair finds."""
    async def nothing(*_):
        return {}

    with monkeypatch.context() as patch:
        patch.setattr(world.repair, "run", nothing)
        world.go()


def test_undo_gives_back_every_file_and_the_correction_does_not_return(world, monkeypatch):
    _faulty(world)
    _update_only(world, monkeypatch)
    before = world.files()
    assert run(world.repair.run(["en"]))["corrected"]
    assert world.files() != before
    last = world.repair.repairs()[0]
    assert run(world.repair.undo(last["id"])) == {"id": last["id"], "kept": []}
    assert world.files() == before
    owned = world.owned()
    assert run(world.repair.run(["en"]))["corrected"] == 0 and world.owned() == owned
    assert ("GAM-G050", "Super Rare") in _printings(world)
    with pytest.raises(RepairRefused):
        run(world.repair.undo(last["id"]))


@pytest.mark.parametrize("through", ["entries", "batch", "file"])
def test_a_price_and_a_date_entered_after_the_repair_are_never_reset(world, monkeypatch, through):
    _lists(world, *_regions((50, 51)))
    world.own(_stack("GAM-G050", "Super Rare", 2), _stack("GAM-G051", "Super Rare", 1))
    world.go()
    new = {"purchase_price": 7.25, "purchase_date": "2026-12-01"}
    if through == "file":  # without an entry in the list of changes
        collection = world.persistence.load_collection("Main.json")
        entry = next(v for v in collection.cards[0].variants if v.set_code == "GAM-DE050").entries[0]
        entry.purchase_price, entry.purchase_date = new.values()
        world.persistence.save_collection(collection, "Main.json")
    else:
        monkeypatch.setattr(common, "persistence", world.persistence)
        monkeypatch.setattr(routes_collections, "changelog_manager", world.operations.changelog)
        app = FastAPI()
        app.dependency_overrides[get_principal] = lambda: SimpleNamespace(scope="admin")
        app.include_router(routes_collections.router)
        api = TestClient(app)
        change = {"entry": {"card_id": 1, "variant_id": generate_variant_id(1, "GAM-DE050", "Super Rare", 1), "condition": "Near Mint",
                  "language": "DE", "first_edition": True, "storage_location": "Box"}, "changes": new}
        answer = api.patch("/api/v1/collections/Main.json/entries", json=change) if through == "entries" else api.post(
            "/api/v1/collections/Main.json/batch", json={"operations": [{"op": "edit", **change}]})
        assert answer.status_code == 200, answer.text
    for operation in world.operations.list():
        with pytest.raises(ConflictError, match="works until one of the corrected cards is changed.*GAM-DE050"):
            world.operations.undo(operation["id"])
    (kept,) = [k for k in run(world.repair.undo(world.repair.repairs()[0]["id"]))["kept"] if k["what"] == "Main.json"]
    assert kept["reason"].startswith("The undo works until one of the corrected cards is changed") and f"{CARD} (GAM-DE050)" in kept["reason"]
    assert "GAM-DE051" not in kept["reason"] and not world.repair.repairs()[0]["undone"]
    prices = {v.set_code: (v.entries[0].purchase_price, v.entries[0].purchase_date)
              for v in world.persistence.load_collection("Main.json").cards[0].variants}
    assert prices == {"GAM-DE050": (7.25, "2026-12-01"), "GAM-DE051": (1.5, "2024-01-02")}


def test_undo_keeps_what_was_changed_since(world):
    _faulty(world)
    world.go()
    collection = world.persistence.load_collection("Main.json")
    collection.description = "written later"
    world.persistence.save_collection(collection, "Main.json")
    run(world.repair.undo(world.repair.repairs()[0]["id"]))
    collection = world.persistence.load_collection("Main.json")
    assert collection.description == "written later" and ("GAM-G050", "Super Rare", 2) in world.owned()


def test_codes_with_letters_that_are_no_region_stay(world):
    """IOC-SE1 and TAMA-IN051 are on the English lists; they are neither Spanish nor Italian."""
    _lists(world, *_regions((1, 51)), ("GAM-SE1", "EN", ["Super Rare"]), ("GAM-IN051", "EN", ["Super Rare"]))
    world.own(_stack("GAM-SE1", "Super Rare", 2, language="EN"), _stack("GAM-IN051", "Super Rare", 1, language="EN"))
    world.go()
    assert world.owned() == {("GAM-SE1", "Super Rare", 2), ("GAM-IN051", "Super Rare", 1)} and not world.topics()


def test_copies_in_several_languages_are_no_proof(world):
    """Even if only one list has the number."""
    _lists(world, *_regions((50, 51), regions=("DE",)), *_regions((51,), regions=("EN", "FR")))
    world.own(_stack("GAM-G050", "Super Rare", 2), _stack("GAM-G050", "Super Rare", 1, language="EN"),
              _stack("GAM-G051", "Super Rare", 1))
    world.go()
    assert world.owned() == {("GAM-G050", "Super Rare", 2), ("GAM-G050", "Super Rare", 1), ("GAM-DE051", "Super Rare", 1)}
    assert [c["set_code"] for c in world.topics()["code"]] == ["GAM-G050"]


def test_stacks_that_were_scanned_at_different_times_are_not_joined(world):
    _lists(world, *_regions((50, 51)))
    world.own(_stack("GAM-G050", "Super Rare", 2, scanned_at="2025-03-03T00:00:00Z"), _stack("GAM-DE050", "Super Rare", 3))
    world.go()
    assert world.owned() == {("GAM-G050", "Super Rare", 2), ("GAM-DE050", "Super Rare", 3)} and list(world.topics()) == ["stacks"]


def test_nothing_changes_if_the_copy_before_the_repair_is_not_whole(world, monkeypatch):
    _lists(world, *_regions((50, 51)))
    world.own(_stack("GAM-G050", "Super Rare", 2))
    before = (world.tmp / "data" / "collections" / "Main.json").read_bytes()
    _update_only(world, monkeypatch)
    real = catalog_repair.shutil.copyfileobj
    monkeypatch.setattr(catalog_repair.shutil, "copyfileobj", lambda source, target, size: real(io.BytesIO(source.read()[:-5]), target, size))
    with pytest.raises(RepairRefused, match="could not be verified"):
        run(world.repair.run(["en"]))
    assert (world.tmp / "data" / "collections" / "Main.json").read_bytes() == before


def test_a_language_that_was_refused_is_tried_again_the_next_night(world, monkeypatch):
    _lists(world, *_regions((50, 51)))
    world.own(_stack("GAM-G050", "Super Rare", 2))
    _update_only(world, monkeypatch)

    async def refuse(*_):
        raise RepairRefused("another program changed the card database")

    with monkeypatch.context() as patch:
        patch.setattr(world.repair, "_language", refuse)
        with pytest.raises(RepairRefused):
            run(world.repair.run(["en"]))
    assert world.owned() == {("GAM-G050", "Super Rare", 2)}
    assert run(world.repair.run(["en"]))["corrected"] == 1 and world.owned() == {("GAM-DE050", "Super Rare", 2)}


def test_a_run_that_only_takes_over_inner_ids_is_not_in_the_list(world):
    _lists(world, *_regions((50, 51)))
    world.own(_stack("GAM-DE050", "Super Rare", 2, vid="7" * 32))
    world.go()
    assert _printings(world)[("GAM-DE050", "Super Rare")] == "7" * 32
    assert world.repair._records() and world.repair.repairs() == [] and world.repair.status()["last"] is None


def test_an_undo_that_was_killed_ends_with_the_next_try(world, monkeypatch):
    _lists(world, *_regions((50, 51)))
    world.own(_stack("GAM-G050", "Super Rare", 2))
    before = world.owned(), totals(world.persistence.load_collection("Main.json"))
    world.go()
    (repair,) = world.repair.repairs()

    class Killed(BaseException):
        pass

    def kill(*_):
        raise Killed

    with monkeypatch.context() as patch:
        patch.setattr(world.operations, "_finish", kill)
        with pytest.raises(Killed):
            run(world.repair.undo(repair["id"]))
    assert run(world.repair.undo(repair["id"]))["kept"] == []
    assert (world.owned(), totals(world.persistence.load_collection("Main.json"))) == before and world.repair.repairs()[0]["undone"]


def test_the_pairs_are_written_card_by_card_as_the_same_json():
    overlay, cards = {"1": [None, {"text": "\u00e4 \" \u2028"}]}, {"2": [{"a": 1}, {"a": [1.5, None]}], "3": [{}, {}]}
    for one, two in ((overlay, cards), ({}, {}), (overlay, {})):
        assert catalog_repair._packed(one, two, ["x"]) == json.dumps(
            {"overlay": one, "cards": two, "unlisted": ["x"]}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def test_two_stacks_in_one_place_are_joined_only_if_nothing_differs(world):
    _lists(world, *_regions((50, 51)))
    world.own(_stack("GAM-G050", "Super Rare", 2), _stack("GAM-DE050", "Super Rare", 3),
              _stack("GAM-G051", "Super Rare", 2, purchase_price=9.0), _stack("GAM-DE051", "Super Rare", 3))
    world.go()
    assert world.owned() == {("GAM-DE050", "Super Rare", 5), ("GAM-G051", "Super Rare", 2), ("GAM-DE051", "Super Rare", 3)}
    assert list(world.topics()) == ["stacks"]
    before = totals(world.persistence.load_collection("Main.json"))
    assert run(world.repair.answer([{"topic": "stacks", "decision": "fix"}]))["corrected"] == 1
    assert ("GAM-DE051", "Super Rare", 5) in world.owned() and totals(world.persistence.load_collection("Main.json")) == before


def test_one_answer_for_a_kind_of_fault(world):
    _lists(world, *_regions((50, 51), ("Gold Rare",)), *_regions((52,), ("Rare", "Ultra Rare")))
    world.own(*[_stack(f"GAM-DE05{n}", "Common", 1) for n in (0, 1)], _stack("GAM-DE052", "New", 1))
    world.go()
    assert {t: len(e) for t, e in world.topics().items()} == {"rarity": 2, "no_rarity": 1}
    assert run(world.repair.answer([{"topic": "rarity", "decision": "keep"}])) == {"answered": 2, "corrected": 0, "skipped": [], "waiting": False}
    assert list(world.topics()) == ["no_rarity"] and ("GAM-DE050", "Common", 1) in world.owned()
    assert run(world.repair.answer([{"topic": "no_rarity", "decision": "fix"}]))["skipped"]
    assert run(world.repair.answer([{"topic": "no_rarity", "decision": "fix", "choice": 1}]))["corrected"] == 1
    assert world.topics() == {} and ("GAM-DE052", "Rare", 1) in world.owned()


def test_two_codes_with_one_inner_id_that_other_files_refer_to_are_asked(world):
    _lists(world, *_regions((50, 51)))
    vid = "1" * 32
    world.own(_stack("GAM-G050", "Super Rare", 2, vid=vid))
    world.own(_stack("GAM-DE051", "Super Rare", 1, vid=vid), name="Other.json")
    (world.tmp / "data" / "notes.json").write_text(json.dumps({"1": {vid: 5}}))
    world.go()
    assert world.owned() == {("GAM-G050", "Super Rare", 2)} and list(world.topics()) == ["used"]


def test_a_printing_from_a_scan_is_confirmed_by_the_list(world):
    _lists(world, *_regions((50, 51)))
    _overlay(world, 1, variants={"a": _add("GAM-DE050", origin="scan", confirmed=False), "b": _add("GAM-DE077", origin="scan", confirmed=False)})
    world.go()
    ops = world.service.overlay.load()["languages"]["en"]["cards"]["1"]["variants"]
    assert {o["data"]["set_code"]: o["confirmed"] for o in ops.values()} == {"GAM-DE050": True, "GAM-DE077": False}


@pytest.mark.parametrize("step", ["_keep", "_write", "_collection", "overlay", "base"])
def test_a_stop_anywhere_leaves_whole_files_and_the_next_run_does_the_rest(world, monkeypatch, step):
    _faulty(world)
    _update_only(world, monkeypatch)
    before = totals(world.persistence.load_collection("Main.json"))

    def full(*_, **__):
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        if step == "overlay":
            patch.setattr(world.service.overlay, "save", full)
        elif step == "base":
            patch.setattr(world.service, "_save_json_file", full)
        else:
            patch.setattr(world.repair, step, full)
        with pytest.raises(OSError):
            run(world.repair.run(["en"]))
    assert totals(world.persistence.load_collection("Main.json")) == before
    world.service._cards_cache.clear()
    _printings(world)  # still readable
    run(world.repair.run(["en"]))
    assert ("GAM-DE053", "Ultra Rare", 4) in world.owned() and ("GAM-G050", "Super Rare") not in _printings(world)


def test_the_api_shows_answers_and_undoes_a_repair(world, monkeypatch):
    monkeypatch.setattr(routes_updates.updates, "catalog_updates", world.updates)
    app = FastAPI()
    app.dependency_overrides[get_principal] = lambda: SimpleNamespace(scope="admin")
    app.include_router(routes_updates.router)
    api = TestClient(app)
    assert api.get("/api/v1/updates/catalog/repair").json() == {"last": None, "groups": []}
    _faulty(world)
    world.go()
    status = api.get("/api/v1/updates/catalog/repair").json()
    group, last = status["groups"][0], status["last"]
    assert (group["topic"], group["title"], group["copies"]) == ("rarity", "Rarity is not on the list of this set", 5) and last["copies"] == 7
    assert group["entries"][0]["options"] == [{"set_code": "GAM-DE054", "rarity": "Gold Rare", "language": None}]
    detail = api.get(f"/api/v1/updates/catalog/repairs/{last['id']}").json()
    assert detail["changes"][0]["kind"] == "owned" and detail["total"] == len(detail["changes"])
    done = api.post("/api/v1/updates/catalog/repair/answers", json={"answers": [{"topic": "rarity", "decision": "fix"}]}).json()
    assert done.pop("undo_id") and done == {"answered": 1, "corrected": 1, "waiting": False, "soon": False, "skipped": []} and ("GAM-DE054", "Gold Rare", 5) in world.owned()
    for repair in api.get("/api/v1/updates/catalog/repairs").json():
        assert api.post(f"/api/v1/updates/catalog/repairs/{repair['id']}/undo").json()["kept"] == []
        assert api.post(f"/api/v1/updates/catalog/repairs/{repair['id']}/undo").status_code == 409
    assert ("GAM-G050", "Super Rare", 2) in world.owned() and ("GAM-DE054", "Common", 5) in world.owned()
    assert api.get("/api/v1/updates/catalog/repairs/nothing").status_code == 404


@pytest.mark.parametrize("seed", range(6))
def test_random_collections_keep_every_copy(world, seed):
    """Whatever is owned: number, cost and every detail of a stack stay, and only listed corrections are made."""
    rng = random.Random(seed)
    _lists(world, *_regions(range(50, 60), rng.choice([("Super Rare",), ("Rare", "Ultra Rare")])), *_regions((70,), regions=("EN", "FR")))
    codes = [f"GAM-{letters}{n:03}" for letters in ("G", "F", "DE", "FR", "EN", "E", "X") for n in (50, 51, 55, 70, 99)]
    stacks = {}
    for _ in range(40):
        card, variant = _stack(rng.choice(codes), rng.choice(["Super Rare", "New", "Common", "Rare"]), rng.randint(1, 4),
                               vid=rng.choice([None, f"id-{rng.randint(1, 9)}"]), purchase_price=rng.choice([None, 1.0, 2.5]),
                               language=rng.choice(["DE", "FR", "EN"]), storage_location=rng.choice([None, "Box"]))
        stacks.setdefault((variant["variant_id"], variant["entries"][0]["language"], variant["entries"][0]["storage_location"]), (card, variant))
    names = {}
    stacks = [s for s in stacks.values() if names.setdefault(s[1]["variant_id"], (s[1]["set_code"], s[1]["rarity"])) == (s[1]["set_code"], s[1]["rarity"])]
    world.own(*stacks)
    before = world.persistence.load_collection("Main.json")
    world.go()
    after = world.persistence.load_collection("Main.json")
    assert totals(before) == totals(after)

    def places(collection: Collection):
        return sorted((e.language, e.storage_location or "", e.purchase_price or 0, e.quantity) for c in collection.cards for v in c.variants
                      for e in v.entries for _ in range(1))

    def copies(collection):
        return sorted(row[:3] for row in places(collection) for _ in range(row[3]))

    assert copies(before) == copies(after)
    assert world.go()["repair"]["corrected"] == 0
    for repair in world.repair.repairs():
        run(world.repair.undo(repair["id"]))
    back = world.persistence.load_collection("Main.json")
    key = lambda c: sorted((v.variant_id, v.set_code, v.rarity, *map(str, e.model_dump().values())) for x in c.cards for v in x.variants for e in v.entries)  # noqa: E731
    assert key(back) == key(before)


def test_old_repairs_are_removed_except_the_first(world, monkeypatch):
    monkeypatch.setattr(catalog_repair, "KEEP_REPAIRS", 2)
    _faulty(world)
    world.go()
    repair = world.updates.repair
    for _ in range(3):
        record = {**repair.record(repair.repairs()[-1]["id"]), "id": str(uuid.uuid4()), "order": time.time_ns(), "changes": [{"id": "x", "kind": "value"}]}
        repair._finish(record, [], repair.state(), None)
    kept = repair.repairs()
    assert len(kept) == 3 and kept[0]["id"] == record["id"] and kept[-1]["copies"] == 7


# the record of a repair, its undo and the guards -----------------------------------


@pytest.mark.parametrize("fault", ["unreadable", "damaged"])
def test_a_record_that_cannot_be_read_stops_the_repair_and_nothing_is_removed(world, monkeypatch, fault):
    _faulty(world)
    world.go()
    monkeypatch.setattr(catalog_repair, "KEEP_REPAIRS", 0)
    path = world.repair._record_path(world.repair.repairs()[0]["id"])
    world.own(_stack("GAM-G051", "Super Rare", 6), name="Other.json")
    real, good = open, open(path, "rb").read()
    if fault == "damaged":
        with open(path, "wb") as handle:
            handle.write(good[:-20])
    else:
        def broken(name, *args, **kwargs):
            if str(name) == path:
                raise OSError(24, "Too many open files")
            return real(name, *args, **kwargs)

        monkeypatch.setattr("builtins.open", broken)
    with pytest.raises(Unreadable):
        run(world.repair.run(["en"]))
    with pytest.raises(Unreadable):
        world.repair.repairs()
    assert world.owned("Other.json") == {("GAM-G051", "Super Rare", 6)}
    if fault == "unreadable":
        monkeypatch.setattr("builtins.open", real)
        assert world.repair.repairs()[0]["copies"] == 7 and open(path, "rb").read() == good


@pytest.mark.parametrize("crash", [False, True])
@pytest.mark.parametrize("step", ["overlay", "base", "collection"])
def test_a_repair_is_listed_with_what_really_happened(world, monkeypatch, step, crash):
    _faulty(world)
    _update_only(world, monkeypatch)
    start = world.files()

    def full(*_, **__):
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(*{"overlay": (world.service.overlay, "save", full), "base": (world.service, "_save_json_file", full),
                        "collection": (world.operations, "run", full)}[step])
        if crash:  # nothing after the failed write ran
            patch.setattr(world.repair, "_settle", lambda _: None)
        with pytest.raises(OSError):
            run(world.repair.run(["en"]))
    listed = world.repair.repairs()
    if step == "overlay":
        assert listed == [] and world.files() == start and not list(world.tmp.glob("catalog/repairs/*"))
        return
    detail = world.repair.detail(listed[0]["id"])  # local edits or catalog were written, no copy was changed
    assert len(listed) == 1 and listed[0]["copies"] == 0 and {c["kind"] for c in detail["changes"]} and world.owned() >= {("GAM-G050", "Super Rare", 2)}
    assert run(world.repair.undo(listed[0]["id"]))["kept"] == [] and world.files() == start


def test_a_crash_after_the_last_write_keeps_the_way_back(world, monkeypatch):
    _faulty(world)
    _update_only(world, monkeypatch)
    start = world.files()
    with monkeypatch.context() as patch:
        patch.setattr(world.repair, "_finish", lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
        patch.setattr(world.repair, "_settle", lambda _: None)
        with pytest.raises(KeyboardInterrupt):
            run(world.repair.run(["en"]))
    assert world.files() != start
    last = CatalogRepair(world.updates, world.persistence, world.operations).repairs()[0]
    assert last["copies"] == 7
    assert run(world.repair.undo(last["id"]))["kept"] == [] and world.files() == start


def test_undo_leaves_a_printing_that_is_used_since_and_can_be_repeated(world, monkeypatch):
    _faulty(world)
    world.own(_stack("GAM-DE050", "Super Rare", 1))
    _update_only(world, monkeypatch)
    start = world.files()
    _overlay(world, 1, variants={"mine": _add("GAM-G052", origin="scan")})
    run(world.repair.run(["en"]))
    new = _printings(world)[("GAM-DE052", "Super Rare")]
    world.own(_stack("GAM-DE052", "Super Rare", 1, vid=new), name="Other.json")
    last = world.repair.repairs()[0]
    done = run(world.repair.undo(last["id"]))
    assert done["kept"] == [{"what": "card 1 (en)", "reason": "a collection uses it"}]
    assert _printings(world)[("GAM-DE052", "Super Rare")] == new
    listed = world.repair.repairs()[0]
    assert (listed["undone"], listed["kept"]) == (False, 1)
    kept_ids = {c["id"] for c in world.repair.record(last["id"])["changes"] if c.get("language") and c["card_id"] == 1}
    assert not kept_ids & {i for i, d in world.store.review()["decided"].items() if d["decision"] == "undone"}
    os.remove(world.tmp / "data" / "collections" / "Other.json")
    assert run(world.repair.undo(last["id"]))["kept"] == [] and ("GAM-G052", "Super Rare") in _printings(world)
    assert world.repair.repairs()[0]["undone"]


def test_undo_leaves_local_edits_that_were_changed_since(world):
    _lists(world, *_regions((50, 51, 52)))
    _overlay(world, 1, variants={"mine": _add("GAM-G052", origin="scan")})
    world.go()
    _overlay(world, 1, variants={"mine": _add("GAM-DE051")})
    last = world.repair.repairs()[0]
    done = run(world.repair.undo(last["id"]))
    assert done["kept"] == [{"what": "card 1 (en)", "reason": "changed since"}] and ("GAM-DE051", "Super Rare") in _printings(world)
    assert not world.repair.repairs()[0]["undone"]


@pytest.mark.parametrize("fault, message", [
    ("card", "drop, add or reorder"), ("order", "drop, add or reorder"), ("text", "other values"), ("printing", "other printings"),
    ("rarity", "other printings"), ("artwork", "artworks"), ("owned", "in use")])
def test_guard_a_repair_that_changes_anything_else_is_refused(world, monkeypatch, fault, message):
    _faulty(world)
    _update_only(world, monkeypatch)
    own = _printings(world)
    world.own(_stack(*list(own)[0], 1, vid=list(own.values())[0]), _stack("GAM-G051", "Super Rare", 1))
    start, planned, real, work = world.files(), [], world.service._view_of, catalog_repair.LanguageRepair.run

    def run_(self):
        planned.append(1)
        return work(self)

    def wrong(*args):
        view, stats = real(*args)
        if planned:
            card = view[0]
            if fault == "card":
                view.pop()
            elif fault == "order":
                view.reverse()
            elif fault == "text":
                card.desc = "Something else"
            elif fault == "printing":
                card.card_sets.pop()
            elif fault == "rarity":
                card.card_sets[-1].set_rarity = "Ghost Rare"
            elif fault == "artwork":
                card.card_sets[-1].image_id = 4711
            else:
                card.card_sets[0].variant_id = "another"
        return view, stats

    monkeypatch.setattr(catalog_repair.LanguageRepair, "run", run_)
    monkeypatch.setattr(world.service, "_view_of", wrong)
    if fault in ("card", "order"):  # not about one card
        with pytest.raises(RepairRefused, match=message):
            run(world.repair.run(["en"]))
    else:
        assert run(world.repair.run(["en"]))["corrected"] == 0
        (question,) = world.repair.status()["groups"][0]["entries"]
        assert question["topic"] == "left" and message in question["reason"] and question["card_id"] == 1
    assert world.files() == start


def _other_card(world):
    """Card 2 has a fault too, in the same collection."""
    _lists(world, *_regions((50, 51)), *[(*row, "Second Mage") for row in _regions((60,))])
    world.own(_stack("GAM-G050", "Super Rare", 2), _stack("GAM-G060", "Super Rare", 3, card=2, image=2))


@pytest.mark.parametrize("languages", [["en"], ["en", "de"], ["de", "en"]])
def test_a_card_that_cannot_be_corrected_does_not_hold_up_the_others(world, monkeypatch, languages):
    _other_card(world)
    if "de" in languages:
        world.web.cards["de"] = world.web.cards["en"]
        run(world.service.fetch_card_database("de"))
    _update_only(world, monkeypatch)
    real = catalog_repair.LanguageRepair._card

    def wrong(self, card):
        card = real(self, card)
        return {**card, "desc": "Something else"} if card["id"] == 1 and self.language == "en" else card

    monkeypatch.setattr(catalog_repair.LanguageRepair, "_card", wrong)
    before = totals(world.persistence.load_collection("Main.json"))
    start = world.files()
    run(world.repair.run(languages))
    assert world.owned() == {("GAM-G050", "Super Rare", 2), ("GAM-DE060", "Super Rare", 3)}
    assert totals(world.persistence.load_collection("Main.json")) == before
    (group,) = world.repair.status()["groups"]
    (question,) = group["entries"]
    assert (question["topic"], question["card_id"], question["copies"], question["name"]) == ("left", 1, 2, CARD)
    assert question["current"]["set_code"] == "GAM-G050" and question["wanted"] == {"set_code": "GAM-DE050", "rarity": "Super Rare"}
    after = world.files()
    cu.write_json(world.store.path("repair"), {**world.repair.state(), "stamp": None})
    assert run(world.repair.run(languages))["corrected"] == 0 and world.files() == after

    # "Keep mine" ends the question; without the fault the card is corrected like any other.
    run(world.repair.answer([{"topic": "left", "decision": "keep"}]))
    assert world.repair.status()["groups"] == []
    assert run(world.repair.undo(world.repair.repairs()[-1]["id"]))["kept"] == [] and world.files() == start
    monkeypatch.setattr(catalog_repair.LanguageRepair, "_card", real)
    cu.write_json(world.store.path("repair"), {**world.repair.state(), "stamp": None})
    run(world.repair.run(languages))
    assert ("GAM-DE050", "Super Rare", 2) in world.owned()


@pytest.mark.parametrize("place", ["printing", "own change", "card", "collection"])
def test_an_unexpected_error_in_one_card_does_not_stop_the_others(world, monkeypatch, place):
    _other_card(world)
    run(world.service.update_card_fields(1, {"desc": "My text."}))
    _update_only(world, monkeypatch)
    owner, name, card_of = {
        "printing": (catalog_repair.catalog_faults, "judge", lambda lists, card_id, *_: card_id),
        "own change": (catalog_repair.LanguageRepair, "_edits", lambda self, card, entry: card["id"]),
        "card": (catalog_repair.LanguageRepair, "_card", lambda self, card: card["id"]),
        "collection": (catalog_repair.CollectionEditor, "correct_printing", lambda collection, card_id, *_: card_id)}[place]
    real = getattr(owner, name)

    def broken(*args, **more):
        if card_of(*args) == 1:
            raise KeyError("something nobody thought of")
        return real(*args, **more)

    monkeypatch.setattr(owner, name, staticmethod(broken) if place == "collection" else broken)
    before = totals(world.persistence.load_collection("Main.json"))
    run(world.repair.run(["en"]))
    assert world.owned() == {("GAM-G050", "Super Rare", 2), ("GAM-DE060", "Super Rare", 3)}
    assert totals(world.persistence.load_collection("Main.json")) == before
    ((question,),) = [group["entries"] for group in world.repair.status()["groups"]]
    assert (question["topic"], question["card_id"], question["name"]) == ("left", 1, CARD) and "unexpected error" in question["reason"]


def test_the_same_unexpected_error_in_many_cards_stops_early_and_is_explained_once(world, monkeypatch, caplog):
    _other_card(world)
    _update_only(world, monkeypatch)
    start = world.files()
    monkeypatch.setattr(catalog_repair, "LEFT_AT_MOST", 1)

    def broken(*_):
        raise KeyError("something nobody thought of")

    monkeypatch.setattr(catalog_repair.catalog_faults, "judge", broken)
    with pytest.raises(RepairRefused, match="More than 1 cards"):
        run(world.repair.run(["en"]))
    lines = [one for one in caplog.records if "could not be looked at" in one.getMessage()]
    assert [bool(one.exc_info) for one in lines] == [True, False] and world.files() == start


def test_a_question_is_answered_while_another_card_cannot_be_corrected(world, monkeypatch):
    _lists(world, *_regions((50,)), *[(code, region, ["Gold Rare"], "Second Mage") for code, region, _ in _regions((60,))])
    world.own(_stack("GAM-G050", "Super Rare", 2), _stack("GAM-DE060", "Common", 3, card=2, image=2))
    _update_only(world, monkeypatch)
    real = catalog_repair.LanguageRepair._card

    def wrong(self, card):
        card = real(self, card)
        return {**card, "desc": "Something else"} if card["id"] == 1 else card

    monkeypatch.setattr(catalog_repair.LanguageRepair, "_card", wrong)
    run(world.repair.run(["en"]))
    assert set(world.topics()) == {"left", "rarity"}
    done = run(world.repair.answer([{"topic": "rarity", "decision": "fix", "choice": 0}]))
    assert (done["answered"], done["waiting"]) == (1, False) and done["corrected"] > 0
    assert world.owned() == {("GAM-G050", "Super Rare", 2), ("GAM-DE060", "Gold Rare", 3)}


def test_with_many_such_cards_the_repair_itself_is_wrong_and_nothing_is_written(world, monkeypatch):
    _other_card(world)
    _update_only(world, monkeypatch)
    start, real = world.files(), catalog_repair.LanguageRepair._card
    monkeypatch.setattr(catalog_repair, "LEFT_AT_MOST", 1)
    monkeypatch.setattr(catalog_repair.LanguageRepair, "_card", lambda self, card: {**real(self, card), "desc": "Something else"})
    with pytest.raises(RepairRefused, match="other values"):
        run(world.repair.run(["en"]))
    assert world.files() == start


@pytest.mark.parametrize("languages", [["en", "de"], ["de", "en"]])
def test_with_many_such_cards_in_one_language_nothing_is_written_in_the_others_either(world, monkeypatch, languages):
    _other_card(world)
    world.web.cards["de"] = world.web.cards["en"]
    run(world.service.fetch_card_database("de"))
    _update_only(world, monkeypatch)
    start, real = world.files(), catalog_repair.LanguageRepair._card
    monkeypatch.setattr(catalog_repair, "LEFT_AT_MOST", 1)

    def wrong(self, card):
        card = real(self, card)
        return {**card, "desc": "Something else"} if self.language == "de" else card

    monkeypatch.setattr(catalog_repair.LanguageRepair, "_card", wrong)
    with pytest.raises(RepairRefused, match="3 cards could not be corrected.*other values"):
        run(world.repair.run(languages))
    assert world.files() == start


@pytest.mark.parametrize("name", ["review_queue.json", "scans/scans_temp.json", "imports/draft.json"])
def test_a_row_without_a_rarity_stays_while_something_uses_it(world, monkeypatch, name):
    """On the production data a saved question of Review named such a row, and that stopped everything."""
    junk = {"set_name": "Gamma", "set_code": "GAM-EN001", "set_rarity": "New", "card_image_id": 1, "variant_id": "a" * 32}
    _other_card(world)
    _update_only(world, monkeypatch)
    path = world.service._get_db_file("en")
    with open(path, encoding="utf-8") as handle:
        cards = json.load(handle)
    real = {**junk, "set_rarity": "Ultra Rare", "variant_id": "b" * 32}
    cards[0]["card_sets"] = [s for s in cards[0]["card_sets"] if s["set_code"] != "GAM-EN001"] + [real, junk]
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(cards, handle)
    world.service._cards_cache.clear()
    user = world.tmp / "data" / name
    user.parent.mkdir(exist_ok=True)
    user.write_text(json.dumps({"items": [{"card_id": 1, "variant_id": "a" * 32}]}))
    run(world.repair.run(["en"]))
    assert world.owned() == {("GAM-DE050", "Super Rare", 2), ("GAM-DE060", "Super Rare", 3)} and world.topics() == {}
    assert _printings(world)["GAM-EN001", "New"] == "a" * 32

    user.write_text("{}")  # answered: nothing uses it any more
    cu.write_json(world.store.path("repair"), {**world.repair.state(), "stamp": None})
    run(world.repair.run(["en"]))
    assert ("GAM-EN001", "New") not in _printings(world) and ("GAM-EN001", "Ultra Rare") in _printings(world)


def test_guard_a_collection_that_would_lose_copies_is_not_written(world, monkeypatch):
    _faulty(world)
    owned, real = world.owned(), catalog_repair.correct_collection

    calls = []

    def wrong(collection, *args):
        found = real(collection, *args)
        calls.append(1)
        if len(calls) > 1:  # not yet when it is tried
            collection.cards[0].variants[0].entries[0].quantity += 1
        return found

    monkeypatch.setattr(catalog_repair, "correct_collection", wrong)
    with pytest.raises(RepairRefused, match="copies or cost"):
        run(world.repair.run(["en"]))
    assert world.owned() == owned and all(not r["copies"] for r in world.repair.repairs())


def test_guard_an_edit_made_while_the_repair_is_prepared_wins(world, monkeypatch):
    _faulty(world)
    _update_only(world, monkeypatch)
    real = world.repair._write

    def late(*args):
        doc = world.service.overlay.load()
        doc["languages"]["en"]["cards"]["2"] = {"variants": {"late": _add("GAM-DE051", image=2)}}
        world.service.overlay.save(doc, summary="meanwhile")
        return real(*args)

    monkeypatch.setattr(world.repair, "_write", late)
    with pytest.raises(RepairRefused, match="changed while"):
        run(world.repair.run(["en"]))
    assert "late" in world.service.overlay.load()["languages"]["en"]["cards"]["2"]["variants"] and world.repair.repairs() == []


def test_guard_a_damaged_copy_is_never_written_back(world):
    _faulty(world)
    world.go()
    last = world.repair.repairs()[0]
    record = world.repair.record(last["id"])
    copy_ = next(f["copy"] for path, f in record["files"].items() if path.endswith("Main.json"))
    with gzip.open(copy_, "wb") as handle:
        handle.write(b'{"name": "Main", "cards": []}')
    with pytest.raises(RepairRefused, match="damaged"):
        run(world.repair.undo(last["id"]))
    assert ("GAM-G050", "Super Rare", 2) in world.owned()  # undone copy by copy
    assert not world.repair.repairs()[0]["undone"]


def test_guard_an_undo_with_local_edits_that_do_not_fit_is_refused(world, monkeypatch):
    _faulty(world)
    world.go()
    real, last = world.service._view_of, world.repair.repairs()[0]
    base = open(world.service._get_db_file("en"), "rb").read()
    monkeypatch.setattr(world.service, "_view_of", lambda *a: (real(*a)[0], {"errors": 1}))
    with pytest.raises(RepairRefused, match="earlier data"):
        run(world.repair.undo(last["id"]))
    assert open(world.service._get_db_file("en"), "rb").read() == base


# a backup at the same time ----------------------------------------------------------


def _one_folder(world):
    """Everything in one data folder, as in the app."""
    data = world.tmp
    (data / "collections").mkdir()
    os.replace(data / "data" / "collections" / "Main.json", data / "collections" / "Main.json")
    world.persistence = PersistenceManager(str(data / "collections"))
    world.operations = Operations(str(data / "operations"), store=world.persistence, changelog=ChangelogManager(str(data / "changelogs")))
    world.updates.repair = world.repair = CatalogRepair(world.updates, world.persistence, world.operations, data_dir=str(data))
    return lambda: {str(p.relative_to(data)): p.read_bytes() for folder in ("db", "catalog", "collections", "changelogs", "operations")
                    for p in (data / folder).rglob("*") if p.is_file() and not p.name.endswith((".lock", ".part")) and p.name != "overlay.last-good.json"
                    and not NOTES.fullmatch(p.name)
                    and "backup" not in p.parts and "pre_overlay" not in p.parts}


def _packed(bundle):
    with zipfile.ZipFile(bundle) as packed:
        return {n[len("data/"):]: packed.read(n) for n in packed.namelist() if n.startswith("data/") and n.split("/")[1] in (
            "db", "catalog", "collections", "changelogs", "operations") and "/backup/" not in n and "/pre_overlay/" not in n}


@pytest.mark.parametrize("first", ["repair", "backup"])
@pytest.mark.parametrize("work", ["repair", "undo"])
def test_a_backup_is_from_before_or_after_a_repair_never_from_the_middle(world, monkeypatch, tmp_path_factory, work, first):
    _faulty(world)
    _update_only(world, monkeypatch)
    everything = _one_folder(world)
    if work == "undo":
        run(world.repair.run(["en"]))
        last = world.repair.repairs()[0]["id"]
    bundle, before = str(tmp_path_factory.mktemp("out") / "b.zip"), everything()
    middle, go_on, failed = threading.Event(), threading.Event(), []

    def other(job):
        def run_job():
            try:
                job()
            except BaseException as exc:  # noqa: BLE001
                failed.append(exc)
        thread = threading.Thread(target=run_job)
        thread.start()
        return thread

    def paused(real):
        def call(*args, **kwargs):
            middle.set()
            assert go_on.wait(30)
            return real(*args, **kwargs)
        return call

    def change_it():
        run(world.repair.run(["en"]) if work == "repair" else world.repair.undo(last))

    def copy():
        backup_service.export_bundle(bundle, str(world.tmp), check_overlay=False)

    if first == "repair":  # the card database is written, the collection not yet; with an undo the other way round
        name = "_collection" if work == "repair" else "_undo_language"
        monkeypatch.setattr(world.repair, name, paused(getattr(world.repair, name)))
        change, threads = change_it, [other(change_it)]
    else:
        monkeypatch.setattr(backup_service.shutil, "copy2", paused(shutil.copy2))
        together, changed = backup_service._copy_together, threading.Event()

        def packed_later(*args):  # packing takes long: the whole change happens before it
            found = together(*args)
            assert changed.wait(60)
            return found

        monkeypatch.setattr(backup_service, "_copy_together", packed_later)

        def change():
            try:
                change_it()
            finally:
                changed.set()

        threads = [other(copy)]
    assert middle.wait(30)
    second = other(copy if first == "repair" else change)
    second.join(0.5)
    waited = second.is_alive()
    go_on.set()
    for thread in [*threads, second]:
        thread.join(60)
    assert not failed and waited
    after = everything()
    assert after != before and _packed(bundle) == (after if first == "repair" else before)


def test_a_repair_that_cannot_wait_for_a_backup_changes_nothing(world, monkeypatch):
    _faulty(world)
    _update_only(world, monkeypatch)
    start = world.files()
    monkeypatch.setattr(cu, "WAIT_FOR_BACKUP", 0.05)
    with one_turn(catalog_lock_file(os.path.dirname(world.service._get_db_file("en"))), 1):
        with pytest.raises(RepairRefused, match="copied"):
            run(world.repair.run(["en"]))
    assert world.files() == start and world.repair.repairs() == []
    assert run(world.repair.run(["en"]))["corrected"]


# without questions -----------------------------------------------------------------


def _slip(world, *codes, ygo=("Super Rare", "Secret Rare")):
    """Codes that YGOPRODeck has in two rarities; the set lists and TCGplayer agree on the first one."""
    world.web.cards["en"] = _changed(c1=lambda c: [_add_printing("Gamma", code, r)(c) for code in codes for r in ygo])
    _lists(world, *[(code, "EN", ["Super Rare"]) for code in codes])


def test_a_rarity_that_two_sources_contradict_goes_if_nothing_uses_it(world, monkeypatch):
    codes = ("GAM-EN070", "GAM-EN071", "GAM-EN072")
    _slip(world, *codes)
    world.go()  # nobody contradicts it yet, so it is there
    assert ("GAM-EN070", "Secret Rare") in _printings(world)
    world.own(_stack("GAM-EN071", "Secret Rare", 2, language="EN"))
    monkeypatch.setattr(catalog_repair, "WRONG_AT_MOST", 0)
    _shop(world, *[(code, CARD, "Super Rare") for code in codes])
    world.go()
    assert ("GAM-EN070", "Secret Rare") in _printings(world)  # so many at once: the lists are wrong
    monkeypatch.setattr(catalog_repair, "WRONG_AT_MOST", 3)
    cu.write_json(world.store.path("repair"), {**world.repair.state(), "stamp": None})
    before = world.files()
    run(world.repair.run(["en"]))
    shown = _printings(world)
    assert {code: {r for c, r in shown if c == code} for code in codes} == {code: {"Super Rare"} for code in codes}
    assert world.owned() == {("GAM-EN071", "Super Rare", 2)} and world.topics() == {}
    last = world.repair.repairs()[0]
    assert {c["before"][0] for c in world.repair.detail(last["id"])["changes"] if c["kind"] == "wrong"} >= {"GAM-EN070", "GAM-EN072"}
    run(world.repair.undo(last["id"]))
    assert {k: v for k, v in world.files().items() if "card_db" in k} == {k: v for k, v in before.items() if "card_db" in k}
    world.go()
    assert ("GAM-EN070", "Secret Rare") in _printings(world)  # not again after an undo


def test_what_the_owner_typed_stays_without_a_question(world):
    world.web.cards["en"] = _changed(c1=lambda c: [_add_printing("Gamma", code, "Prismatic Secret Rare")(c) for code in ("GAM-EN070", "GAM-EN071")])
    _lists(world, *_regions((70, 71), ("Prismatic Secret Rare",), ("EN",)))
    _overlay(world, 1, variants={"typed": _add("GAM-EN070", "Secret Rare"), "imported": _add("GAM-EN071", "Secret Rare")})
    path = catalog_migration.report_path(os.path.dirname(world.service._get_db_file("en")), "en")
    catalog_migration.write_report(path, {"items": {"variant_adds": [{"card_id": 1, "set_code": "GAM-EN071", "set_rarity": "Secret Rare"}], "field_edits": []}})
    world.go()
    shown = _printings(world)
    assert ("GAM-EN070", "Secret Rare") in shown and ("GAM-EN071", "Secret Rare") not in shown and world.topics() == {}


@pytest.mark.parametrize("typed", [False, True])
def test_a_value_of_an_old_import_gives_way_and_a_typed_one_stays(world, monkeypatch, typed):
    async def cards(_, ids):
        return {i: {"kind": "monster", "race": "Dragon", "names": {}} for i in ids}

    monkeypatch.setattr("src.services.yugipedia_sets.cards", cards)
    path = catalog_migration.report_path(os.path.dirname(world.service._get_db_file("en")), "en")
    theirs = "Machine"
    if typed:
        with audit.batch("Edit card"):
            audit.record("card", 1, "update", before={"race": theirs}, after={"race": "Fiend"}, metadata={"language": "en"})
    _overlay(world, 1, fields={"race": "Fiend"})
    catalog_migration.write_report(path, {"items": {"variant_adds": [], "field_edits": [
        {"card_id": 1, "fields": {"race": {"local": "Fiend", "upstream": theirs}}}, {"card_id": 1, "fields": {"desc": {"local": "x", "upstream": "y"}}}]}})
    monkeypatch.setitem(world.web.cards["en"][0], "race", "Dragon")
    world.go()
    assert run(world.service.load_card_database("en"))[0].race == ("Fiend" if typed else "Dragon") and world.topics() == {}


def test_a_proposal_of_review_that_is_no_rarity_does_not_keep_it(world):
    _lists(world, *_regions((70,), ("Rare",), ("EN",)))
    world.web.cards["en"] = _changed(c1=lambda c: [_add_printing("Gamma", "GAM-EN070", r)(c) for r in ("Rare",)])
    world.go()
    base = json.loads(open(world.service._get_db_file("en"), encoding="utf-8").read())
    vid = generate_variant_id(1, "GAM-EN070", "2", 1)
    base[0]["card_sets"].append({"variant_id": vid, "set_name": "Gamma", "set_code": "GAM-EN070", "set_rarity": "2", "card_image_id": 1})
    world.service._save_json_file(world.service._get_db_file("en"), base)
    world.service._cards_cache.clear()
    queue = world.tmp / "data" / "review_queue.json"
    queue.write_text(json.dumps({"items": [{"id": "a", "variant_id": None, "candidates": [{"variant_id": vid, "rarity": "2"}]}]}))
    run(world.repair.run(["en"]))
    assert {r for c, r in _printings(world) if c == "GAM-EN070"} == {"Rare"}


def _many(world, monkeypatch, at_most=3):
    monkeypatch.setattr(catalog_repair, "OWNED_AT_MOST", at_most)
    _lists(world, *_regions(range(50, 54)))
    world.own(*[_stack(f"GAM-G05{n}", "Super Rare", 2) for n in range(4)], _stack("GAM-DE050", "super rare", 1, storage_location=None))


def test_very_many_corrections_at_once_are_one_question(world, monkeypatch):
    _many(world, monkeypatch)
    before = world.owned()
    world.go()
    (group,) = world.repair.status()["groups"]
    assert group["topic"] == "many" and group["copies"] == 8 and "GAM-G050 Super Rare → GAM-DE050 Super Rare" in group["entries"][0]["reason"]
    assert {o for o in world.owned() if o[0] != "GAM-DE050"} == {o for o in before if o[0] != "GAM-DE050"}
    done = run(world.updates.answers.about_repair([{"topic": "many", "decision": "fix"}]))
    assert done["answered"] == 1 and {code for code, *_ in world.owned()} == {f"GAM-DE05{n}" for n in range(4)} and world.topics() == {}
    run(world.updates.answers.undo(done["undo_id"]))
    assert {code for code, *_ in world.owned()} >= {f"GAM-G05{n}" for n in range(4)} and list(world.topics()) == ["many"]
    run(world.repair.answer([{"topic": "many", "decision": "keep"}]))
    world.go()
    assert world.topics() == {} and ("GAM-G050", "Super Rare", 2) in world.owned()


def test_the_limits_do_not_grow_with_the_collection(world):
    """25 corrections of what is owned, whatever the size of the collection; the next one makes it a question."""
    assert catalog_repair.OWNED_AT_MOST == 25 and catalog_repair.WRONG_AT_MOST <= 300
    numbers = range(100, 126)
    _lists(world, *_regions(numbers), *_regions((50,)))
    good = [_stack("GAM-DE050", "Super Rare", 1, storage_position=f"P{n}") for n in range(900)]
    world.own(*good, *[_stack(f"GAM-G{n}", "Super Rare") for n in numbers])
    world.go()
    assert list(world.topics()) == ["many"] and not {f"GAM-DE{n}" for n in numbers} & {code for code, *_ in world.owned()}
    world.own(*good, *[_stack(f"GAM-G{n}", "Super Rare") for n in numbers[1:]])
    run(world.repair.run(["en"]))
    assert world.topics() == {} and {f"GAM-DE{n}" for n in numbers[1:]} <= {code for code, *_ in world.owned()}


def test_repair_now_needs_no_source(world, monkeypatch):
    monkeypatch.setattr(routes_updates.updates, "catalog_updates", world.updates)
    app = FastAPI()
    app.dependency_overrides[get_principal] = lambda: SimpleNamespace(scope="admin")
    app.include_router(routes_updates.router)
    api = TestClient(app)
    _faulty(world)
    world.go()
    assert api.post("/api/v1/updates/catalog/repair").json() == {"corrected": 0, "questions": 1, "repair": None}
    collection = world.persistence.load_collection("Main.json")
    collection.cards[0].variants.append(CollectionVariant(**_stack("GAM-G052", "Super Rare")[1]))
    world.persistence.save_collection(collection, "Main.json")
    world.web.calls.clear()
    done = api.post("/api/v1/updates/catalog/repair").json()
    assert done["corrected"] == 1 and ("GAM-DE052", "Super Rare", 1) in world.owned() and world.web.calls == []
    assert api.post(f"/api/v1/updates/catalog/repairs/{done['repair']}/undo").json()["kept"] == []
    with world.repair._busy:
        refused = api.post("/api/v1/updates/catalog/repair")
    assert refused.status_code == 409 and refused.json()["detail"] == "The catalog is being checked at the moment. Try again in a few minutes"


def test_copies_that_look_exactly_like_kept_ones_are_named_as_such(world):
    _lists(world, *_regions((50, 51)))
    world.own(_stack("GAM-DE050", "Super Rare", 1, language="EN"))
    world.go()
    (kind,) = world.topics()
    assert run(world.repair.answer([{"topic": kind, "decision": "keep"}]))["answered"] == 1
    collection = world.persistence.load_collection("Main.json")
    entries = collection.cards[0].variants[0].entries
    entries.append(entries[0].model_copy(update={"purchase_price": 9.0}))  # equal in all but the price
    world.persistence.save_collection(collection, "Main.json")
    world.go()
    (topic,) = world.topics()
    done = run(world.repair.answer([{"topic": topic, "decision": "fix", "choice": 0}]))
    assert done["answered"] == 0 and "exactly like" in done["skipped"][0]["reason"]


def test_an_equal_copy_in_the_place_of_a_kept_one_that_was_moved_is_asked_about(world):
    _lists(world, *_regions((50, 51)))
    world.own(_stack("GAM-DE050", "Super Rare", 1, language="EN"))
    world.go()
    (kind,) = world.topics()
    run(world.repair.answer([{"topic": kind, "decision": "keep"}]))
    collection = world.persistence.load_collection("Main.json")
    entries = collection.cards[0].variants[0].entries
    old = entries[0].model_copy()
    entries[0].storage_position = "7"
    world.persistence.save_collection(collection, "Main.json")
    world.go()  # the kept one is known at its new place
    assert not world.topics()
    collection = world.persistence.load_collection("Main.json")
    collection.cards[0].variants[0].entries.append(old)
    world.persistence.save_collection(collection, "Main.json")
    world.go()
    assert list(world.topics()) == [kind]
    run(world.repair.answer([{"topic": kind, "decision": "keep"}]))
    world.go()
    assert not world.topics()


@pytest.mark.parametrize("whole", [False, True])
def test_what_is_kept_for_an_undo_is_small_and_gives_the_same(world, monkeypatch, whole):
    """``whole``: the copy of the collection as older versions kept it."""
    _faulty(world)
    collection = world.persistence.load_collection("Main.json")
    collection.cards += [collection.cards[0].model_copy(deep=True, update={"card_id": 90000 + n, "name": f"Invented {n}"}) for n in range(300)]
    for number, card in enumerate(collection.cards[-300:]):
        for variant in card.variants:
            variant.set_code = f"INV-EN{number:03d}"
            variant.variant_id = generate_variant_id(card.card_id, variant.set_code, variant.rarity, variant.image_id)
    world.persistence.save_collection(collection, "Main.json")
    _update_only(world, monkeypatch)
    if whole:
        monkeypatch.setattr(catalog_repair.CatalogRepair, "_shrink", lambda *_: None)
    before = world.files()
    assert run(world.repair.run(["en"]))["corrected"]
    last = world.repair.repairs()[0]
    folder = os.path.dirname(world.repair._record_path(last["id"]))
    assert not [name for name in os.listdir(folder) if name.startswith("before-card")]
    if not whole:
        with open(os.path.join(world.persistence.data_dir, "Main.json"), "rb") as handle:
            full = len(gzip.compress(handle.read()))
        assert os.path.getsize(os.path.join(folder, "before-Main.json.delta.gz")) < full / 3
        assert not os.path.exists(os.path.join(folder, "before-Main.json.gz"))
    assert run(world.repair.undo(last["id"])) == {"id": last["id"], "kept": []}
    assert world.files() == before
