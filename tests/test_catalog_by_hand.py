"""What a person entered by hand is asked about, never written over; copies that are stored with the wrong card go to the right one."""

import json
import time

import pytest

import src.services.catalog_updates as cu
from src.core.audit import audit
from src.core.changelog_manager import ChangelogManager
from src.core.models import CollectionEntry, CollectionVariant
from src.core.utils import generate_variant_id
from src.services import catalog_faults, catalog_migration, catalog_repair
from src.services.catalog_by_hand import ByHand
from src.services.catalog_repair import CatalogRepair, RepairRefused
from src.services.price_history import PriceHistoryStore
from src.services.review_queue import ReviewQueueService
from tests import test_catalog_repair_ledger as ledger_tests
from tests.test_catalog_auto import _add as _add_printing
from tests.test_catalog_auto import _changed, _shop, env  # noqa: F401 (fixtures)
from tests.test_catalog_base import run
from tests.test_catalog_repair import _add, _lists, _overlay, _printings, _regions, _stack, _update_only, world  # noqa: F401 (fixtures)

WRONG, RIGHT = ("GAM-EN070", "Secret Rare"), ("GAM-EN070", "Prismatic Secret Rare")


def _data(printing, card=1):
    return {"card_id": card, "name": "First Dragon", "set_code": printing[0], "rarity": printing[1], "variant_id": "v", "image_id": card}


def _sources(world, voices=3):  # noqa: F811
    """Yugipedia and TCGplayer, and with 3 YGOPRODeck too, have only the right rarity."""
    if voices == 3:
        world.web.cards["en"] = _changed(c1=_add_printing("Gamma", *RIGHT))
    _lists(world, (RIGHT[0], "EN", [RIGHT[1]]))
    _shop(world, (RIGHT[0], "First Dragon", RIGHT[1]))
    world.own(_stack(*WRONG, 2, language="EN"))


def _entered(world, how, printing=WRONG):  # noqa: F811
    log = world.operations.changelog
    if how == "added":
        log.log_change("Main.json", "ADD", _data(printing), 2)
    elif how == "in the card database":
        with audit.batch("Add card variant"):
            audit.record("card", 1, "update", before={"card_sets": {}}, after={"card_sets": {"v": {"set_code": printing[0], "set_rarity": printing[1]}}},
                         metadata={"language": "en"})
    elif how == "in the old scan page":
        log.log_change("scan_temp", "ADD", _data((printing[0], "Rare")), 1)
        log.log_change("scan_temp", "REMOVE", _data((printing[0], "Rare")), 1)
        log.log_change("scan_temp", "ADD", _data(printing), 1)
    elif how == "in the scan page":
        audit.record("scan_session", "session", "change", before={"a": _data((printing[0], "Rare"))}, after={"a": _data(printing)}, source="scan")
    elif how == "typed":
        op = _add(*printing)
        _overlay(world, 1, variants={"v": {**op, "data": {**op["data"], "set_name": "Custom Set"}}})
        catalog_migration.write_report(catalog_migration.report_path("db", "en"), {"items": {"field_edits": [], "variant_adds": [
            {"card_id": 1, "set_code": printing[0], "set_rarity": printing[1]}]}})
    elif how == "scanned":
        log.log_batch_change("Main.json", "Batch Add from Scan", [{"action": "ADD", "quantity": 2, "card_data": _data(printing)}])
    elif how == "moved":
        log.log_batch_change("Main.json", "Moved First Dragon", [{"action": "REMOVE", "quantity": 2, "card_data": _data(printing)},
                                                                 {"action": "ADD", "quantity": 2, "card_data": _data(printing)}])
    elif how == "refreshed":
        with audit.batch("Card database refresh"):
            audit.record("card", 1, "update", before={"card_sets": {}}, after={"card_sets": {"v": {"set_code": printing[0], "set_rarity": printing[1]}}})


BY_HAND = ("added", "in the card database", "in the old scan page", "in the scan page", "typed")


@pytest.mark.parametrize("how", [*BY_HAND, "scanned", "moved", "refreshed", "not at all"])
def test_what_somebody_entered_is_asked_once_with_what_each_source_has(world, how):  # noqa: F811
    _sources(world, voices=2)
    _entered(world, how)
    world.go()
    if how not in BY_HAND:
        assert world.topics() == {} and world.owned() == {(*RIGHT, 2)}
        return
    assert world.owned() == {(*WRONG, 2)} and list(world.topics()) == ["by_hand"]
    (question,) = world.repair.status()["groups"][0]["entries"]
    assert "you entered this" in question["reason"]
    assert "Yugipedia: Prismatic Secret Rare; YGOPRODeck: not listed; TCGplayer: Prismatic Secret Rare" in question["reason"]
    run(world.repair.answer([{"topic": "by_hand", "decision": "keep"}]))
    world.go()
    assert world.topics() == {} and world.owned() == {(*WRONG, 2)}


def test_the_answer_corrects_it(world):  # noqa: F811
    _sources(world, voices=2)
    _entered(world, "added")
    world.go()
    run(world.repair.answer([{"topic": "by_hand", "decision": "fix"}]))
    assert world.topics() == {} and world.owned() == {(*RIGHT, 2)}


def test_an_entry_that_one_source_has_stays(world):  # noqa: F811
    """Two sources call it a common; the third one has the short print too."""
    mine = ("GAM-G050", "Short Print")
    world.web.cards["en"] = _changed(c1=lambda c: [_add_printing("Gamma", mine[0], r)(c) for r in ("Common", "Short Print")])
    _lists(world, (mine[0], "DE", ["Common"]))
    _shop(world, (mine[0], "First Dragon", "Common"))
    world.own(_stack(*mine, 1))
    _entered(world, "added", mine)
    world.go()
    assert world.owned() == {(*mine, 1)}


@pytest.mark.parametrize("again", ["undone", "entered again"])
def test_a_slip_that_all_three_sources_contradict_is_corrected_until_the_person_insists(world, again, monkeypatch):  # noqa: F811
    _sources(world)
    _entered(world, "added")
    world.go()
    assert world.topics() == {} and world.owned() == {(*RIGHT, 2)}
    (last,) = world.repair.repairs()
    (change,) = [c for c in world.repair.detail(last["id"])["changes"] if c["kind"] == "owned"]
    assert (change["before"], change["after"], change["copies"]) == ([*WRONG], [*RIGHT], 2)
    world.go()
    assert len(world.repair.repairs()) == 1
    if again == "undone":
        assert run(world.repair.undo(last["id"]))["kept"] == []
    else:
        world.own(_stack(*WRONG, 2, language="EN"))
        real = time.time_ns
        with monkeypatch.context() as later:
            later.setattr(time, "time_ns", lambda: real() + 60 * 10**9)
            _entered(world, "added")
    for _ in range(2):
        world.go()
        assert world.topics() == {} and world.owned() == {(*WRONG, 2)}


def test_a_code_that_no_scanner_wrote_is_asked_unless_all_three_agree(world):  # noqa: F811
    _lists(world, *_regions((50, 51)))
    world.own(_stack("GAM-IN050", "Super Rare", 1, language="EN"), _stack("GAM-G051", "Super Rare", 1))
    world.go()
    assert world.owned() == {("GAM-IN050", "Super Rare", 1), ("GAM-DE051", "Super Rare", 1)} and list(world.topics()) == ["by_hand"]
    world.web.cards["en"] = _changed(c1=_add_printing("Gamma", "GAM-EN050", "Super Rare"))
    _shop(world, ("GAM-EN050", "First Dragon", "Super Rare"))
    world.go()
    assert ("GAM-EN050", "Super Rare", 1) in world.owned() and world.topics() == {}


def test_a_history_that_cannot_be_read_stops_the_repair(world, monkeypatch):  # noqa: F811
    _sources(world, voices=2)
    _entered(world, "added")
    _update_only(world, monkeypatch)
    real = open

    def broken(name, *args, **kwargs):
        if str(name).endswith("Main.json.log"):
            raise OSError(24, "Too many open files")
        return real(name, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr("builtins.open", broken)
        with pytest.raises(OSError):
            run(world.repair.run(["en"]))
    assert world.owned() == {(*WRONG, 2)}


def test_a_level_that_somebody_typed_stays():
    link = {"type": "Link Monster", "level": None, "linkval": 2}, {"kind": "monster", "link": True, "linkval": 2}
    assert catalog_faults.judge_field("level", 2, *link, "en").state == "fix"
    assert catalog_faults.judge_field("level", 2, *link, "en", False, True).state == "fine"


# limits ------------------------------------------------------------------------------


def _old_values(world, **cards):  # noqa: F811
    """Local values that an earlier import wrote: ``c1={"race": "Fiend"}``."""
    rows = []
    for key, fields in cards.items():
        number = int(key[1:])
        _overlay(world, number, fields=dict(fields))
        rows.append({"card_id": number, "fields": {name: {"local": value, "upstream": "x"} for name, value in fields.items()}})
    catalog_migration.write_report(catalog_migration.report_path("db", "en"), {"items": {"variant_adds": [], "field_edits": rows}})


def _yugipedia(monkeypatch, **more):
    """What it says about the cards: ``c1={"names": {"en": "First Dragon"}}``."""
    async def cards(_, ids):
        return {i: {"kind": "monster", "names": {}, **more[f"c{i}"]} for i in ids if f"c{i}" in more}

    monkeypatch.setattr("src.services.yugipedia_sets.cards", cards)


def _view(world):  # noqa: F811
    return {card.id: card for card in run(world.service.load_card_database("en"))}


def test_names_of_owned_cards_count_towards_the_limit(world, monkeypatch):  # noqa: F811
    right = world.web.cards["en"][0]["name"]
    _yugipedia(monkeypatch, c1={"names": {"en": right}})
    _old_values(world, c1={"name": "Dragon the First"})
    _lists(world, *_regions((50,)))
    world.own(_stack("GAM-DE050", "Super Rare", 1))
    monkeypatch.setattr(catalog_repair, "OWNED_AT_MOST", 0)
    world.go()
    (question,) = world.repair.status()["groups"][0]["entries"]
    assert question["topic"] == "many" and "name of card 1" in question["reason"] and _view(world)[1].name == "Dragon the First"
    run(world.repair.answer([{"topic": "many", "decision": "fix"}]))
    assert _view(world)[1].name == right and world.topics() == {}


# another card ------------------------------------------------------------------------


@pytest.fixture
def swapped(world, monkeypatch):  # noqa: F811
    """Cards 1 and 2 have each other's names; the copies of the second one are stored with the first."""
    names = world.names = [card["name"] for card in world.web.cards["en"][:2]]
    _yugipedia(monkeypatch, c1={"names": {"en": names[0]}}, c2={"names": {"en": names[1]}})
    _old_values(world, c1={"name": names[1]}, c2={"name": names[0]})
    _lists(world, *[(f"GAM-{region}{number:03}", region, ["Super Rare"], name) for name, number in zip(names, (50, 60)) for region in ("EN", "DE")])

    def own(*stacks, called=1):
        world.own(*stacks)
        path = world.tmp / "data" / "collections" / "Main.json"
        document = json.loads(path.read_text())
        for card in document["cards"]:
            card["name"] = names[called]
        path.write_text(json.dumps(document))

    world.own_named = own
    world.cards = lambda: {(c.card_id, c.name, v.set_code, v.image_id, v.variant_id == generate_variant_id(c.card_id, v.set_code, v.rarity, v.image_id)):
                           sum(e.quantity for e in v.entries) for c in world.persistence.load_collection("Main.json").cards for v in c.variants}
    return world


def test_copies_go_to_the_card_that_their_code_and_name_say(swapped, monkeypatch):
    swapped.own_named(_stack("GAM-DE060", "Super Rare", 3), _stack("GAM-DE060", "Super Rare", 1, storage_location=None))
    _update_only(swapped, monkeypatch)
    before, start = swapped.cards(), swapped.files()
    assert before == {(1, swapped.names[1], "GAM-DE060", 1, True): 4}
    run(swapped.repair.run(["en"]))
    assert swapped.cards() == {(2, swapped.names[1], "GAM-DE060", 2, True): 4} and swapped.topics() == {}
    assert [_view(swapped)[n].name for n in (1, 2)] == swapped.names
    (last,) = swapped.repair.repairs()
    (change,) = [c for c in swapped.repair.detail(last["id"])["changes"] if c["kind"] == "owned"]
    assert (change["before"], change["after"], change["copies"]) == ({"card": 1}, {"card": 2}, 4)
    cu.write_json(swapped.store.path("repair"), {**swapped.repair.state(), "stamp": None})
    assert run(swapped.repair.run(["en"]))["corrected"] == 0
    assert run(swapped.repair.undo(last["id"]))["kept"] == [] and swapped.files() == start
    run(swapped.repair.run(["en"]))
    assert swapped.cards() == before and _view(swapped)[1].name == swapped.names[1] and swapped.topics() == {}


def test_a_stop_between_the_names_and_the_copies_is_made_good(swapped, monkeypatch):
    swapped.own_named(_stack("GAM-DE060", "Super Rare", 3))
    _update_only(swapped, monkeypatch)
    with monkeypatch.context() as patch:
        patch.setattr(swapped.repair, "_collection", lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
        patch.setattr(swapped.repair, "_settle", lambda _: None)
        with pytest.raises(KeyboardInterrupt):
            run(swapped.repair.run(["en"]))
    assert _view(swapped)[1].name == swapped.names[0] and [c for c, *_ in swapped.cards()] == [1]
    swapped.updates.repair = again = CatalogRepair(swapped.updates, swapped.persistence, swapped.operations)
    run(again.run(["en"]))
    assert swapped.cards() == {(2, swapped.names[1], "GAM-DE060", 2, True): 3}


@pytest.mark.parametrize("why, code", [("a code of the other card", "GAM-DE050"), ("a code on no list", "GAM-DE099"), ("a deck", "GAM-DE060")])
@pytest.mark.parametrize("answer", ["keep", "fix"])
def test_a_card_never_becomes_another_one_without_a_question(swapped, why, code, answer):
    swapped.own_named(_stack(code, "Super Rare", 3))
    if why == "a deck":
        folder = swapped.tmp / "data" / "decks"
        folder.mkdir(exist_ok=True)
        (folder / "One.ydk").write_text("#main\n1\n#extra\n!side\n")
    swapped.go()
    owned = swapped.cards()
    assert list(owned.values()) == [3] and [c for c, *_ in owned] == [1] and _view(swapped)[1].name == swapped.names[1]
    (question,) = swapped.repair.status()["groups"][0]["entries"]
    assert (question["topic"], question["current"], question["proposed"], question["copies"]) == ("name", swapped.names[1], swapped.names[0], 3)
    run(swapped.repair.answer([{"topic": "name", "decision": answer}]))
    swapped.go()
    assert swapped.topics() == {} and _view(swapped)[1].name == swapped.names[answer == "keep"]
    if answer == "keep":
        assert swapped.cards() == owned


def test_copies_that_would_join_others_with_another_price_are_asked(swapped):
    swapped.own_named(_stack("GAM-DE060", "Super Rare", 3), _stack("GAM-DE060", "Super Rare", 1, card=2, image=2, purchase_price=9))
    swapped.go()
    assert sorted(swapped.cards().values()) == [1, 3] and "stacks" in swapped.topics()
    run(swapped.repair.answer([{"topic": "stacks", "decision": "fix"}]))
    assert swapped.cards() == {(2, swapped.names[1], "GAM-DE060", 2, True): 4}


# a stop --------------------------------------------------------------------------------


@pytest.mark.parametrize("through", ["the next update", "the next repair", "the list"])
@pytest.mark.parametrize("fails", ["killed", "no space"])
def test_a_stop_between_local_edits_and_cards_is_mended(world, monkeypatch, through, fails):  # noqa: F811
    """The local value is gone already, the wrong one is still in the cards: nobody could find it later."""
    monkeypatch.setitem(world.web.cards["en"][0], "race", "Dragon")
    _update_only(world, monkeypatch)
    path = world.service._get_db_file("en")
    with open(path, encoding="utf-8") as handle:
        base = json.load(handle)
    theirs, base[0]["race"] = "Dragon", "Fiend"
    world.service._save_json_file(path, base)
    _old_values(world, c1={"race": "Fiend"})
    _yugipedia(monkeypatch, c1={"race": theirs})
    real = world.service._save_json_file

    def stop(where, *args):
        if "card_db" in str(where):
            raise KeyboardInterrupt if fails == "killed" else OSError(28, "No space left on device")
        return real(where, *args)

    with monkeypatch.context() as patch:
        patch.setattr(world.service, "_save_json_file", stop)
        if fails == "killed":
            patch.setattr(world.repair, "_settle", lambda _: None)
        with pytest.raises((KeyboardInterrupt, OSError)):
            run(world.repair.run(["en"]))
        if fails == "no space":  # still full: nothing goes on before it is mended
            with pytest.raises(RepairRefused, match="interrupted"):
                run(world.repair.run(["en"]))
    world.service._cards_cache.clear()
    assert "1" not in world.service.overlay.load()["languages"]["en"]["cards"] and _view(world)[1].race == "Fiend"
    if through == "the next update":
        world.go()
    elif through == "the next repair":
        run(world.repair.run(["en"]))
    else:
        assert world.repair.repairs()[0]["corrected"] == 1
    world.service._cards_cache.clear()
    assert _view(world)[1].race == theirs
    (last,) = world.repair.repairs()
    assert run(world.repair.undo(last["id"]))["kept"] == [] and _view(world)[1].race == "Fiend"


def test_an_empty_history_has_nothing(tmp_path):
    audit.set_directory(str(tmp_path / "audit"))
    try:
        assert ByHand().read(ChangelogManager(str(tmp_path)), ["Main.json"], []).printings == {}
    finally:
        audit.set_directory(None)


# doubles and languages --------------------------------------------------------------------


def _stacks(world):  # noqa: F811
    return {(v.set_code, v.variant_id): sorted((e.storage_location or "", e.quantity) for e in v.entries)
            for c in world.persistence.load_collection("Main.json").cards for v in c.variants}


def test_a_corrected_code_joins_the_printing_that_is_there(world, monkeypatch):  # noqa: F811
    """One printing, in the collection and in the catalog; stacks in the same place are one with the sum."""
    world.web.cards["en"] = _changed(c1=_add_printing("Gamma", "GAM-EN051", "Super Rare"))
    _lists(world, *_regions((50, 51)))
    _shop(world, ("GAM-EN051", "First Dragon", "Super Rare"))
    _overlay(world, 1, variants={"typed": _add("GAM-IN051")})
    here = {"language": "EN"}
    world.own(_stack("GAM-IN051", "Super Rare", 1, **here), _stack("GAM-IN051", "Super Rare", 2, storage_location=None, **here),
              _stack("GAM-EN051", "Super Rare", 4, **here), _stack("GAM-EN051", "Super Rare", 5, storage_location="Other", **here))
    _update_only(world, monkeypatch)
    before, start = _stacks(world), world.files()
    run(world.repair.run(["en"]))
    ((code, vid), stacks), = _stacks(world).items()
    assert code == "GAM-EN051" and stacks == [("", 2), ("Box", 5), ("Other", 5)]
    rows = [s for s in _view(world)[1].card_sets if s.set_code in ("GAM-EN051", "GAM-IN051")]
    assert [(s.set_code, s.variant_id) for s in rows] == [("GAM-EN051", vid)]
    assert run(world.repair.undo(world.repair.repairs()[0]["id"]))["kept"] == [] and _stacks(world) == before and world.files() == start


@pytest.mark.parametrize("owned", ["nothing", "the added one", "the listed one"])
def test_an_added_printing_that_a_source_has_too_is_there_once(world, monkeypatch, owned):  # noqa: F811
    world.web.cards["en"] = _changed(c1=_add_printing("Gamma", "GAM-EN051", "Super Rare"))
    _lists(world, *_regions((51,)))
    _update_only(world, monkeypatch)
    listed = _printings(world)[("GAM-EN051", "Super Rare")]
    _overlay(world, 1, variants={"added": _add("GAM-EN051", "super rare"), "twice": _add("GAM-EN051")})
    mine = {"nothing": None, "the added one": "added", "the listed one": listed}[owned]
    if mine:
        world.own(_stack("GAM-EN051", "Super Rare", 2, vid=mine, language="EN"))
    start = world.files()
    run(world.repair.run(["en"]))
    rows = [s.variant_id for s in _view(world)[1].card_sets if s.set_code == "GAM-EN051"]
    assert rows == [mine or listed]
    assert run(world.repair.undo(world.repair.repairs()[0]["id"]))["kept"] == [] and world.files() == start


def test_one_printing_with_two_inner_ids_is_one_stack(world):  # noqa: F811
    _lists(world, *_regions((51,)))
    world.own(_stack("GAM-DE051", "Super Rare", 1, vid="old-1"), _stack("GAM-DE051", "Super Rare", 2, vid="old-2"))
    world.go()
    assert world.owned() == {("GAM-DE051", "Super Rare", 3)} and world.topics() == {}


def test_code_and_language_that_do_not_match_are_asked(world):  # noqa: F811
    _lists(world, *_regions((50, 51, 52, 53)), ("GAM-054", "EN", ["Super Rare"]), ("GAM-055", "EN", ["Super Rare"]), ("GAM-DE055", "DE", ["Super Rare"]))
    world.own(_stack("GAM-EN050", "Super Rare", 1), _stack("GAM-EN051", "Super Rare", 2), _stack("GAM-EN051", "Super Rare", 3, language="EN"),
              _stack("GAM-DE052", "Super Rare", 4, language="EN"), _stack("GAM-DE053", "Super Rare", 5),
              _stack("GAM-054", "Super Rare", 6), _stack("GAM-055", "Super Rare", 7, language="EN"))
    world.go()
    before = world.owned()
    groups = {group["topic"]: group for group in world.repair.status()["groups"]}
    assert {topic: (group["title"], len(group["entries"])) for topic, group in groups.items()} == {
        "other_code:DE": ("German copies with an English code", 2), "other_language:DE": ("English copies with a German code", 1)}
    asked = {q["current"]["set_code"]: q for group in groups.values() for q in group["entries"]}
    assert all(q["suggested"] for q in asked.values()) and {code: (q["current"]["language"], q["copies"]) for code, q in asked.items()} == {
        "GAM-EN050": ("DE", 1), "GAM-EN051": ("DE", 2), "GAM-DE052": ("EN", 4)}  # the only code of a set is for all languages
    assert [(o["set_code"], o["language"]) for o in asked["GAM-EN050"]["options"]] == [("GAM-DE050", "DE"), ("GAM-EN050", "EN")]
    done = run(world.updates.answers.about_repair([{"topic": topic, "decision": "fix"} for topic in groups]))
    assert world.topics() == {}
    found = {(v.set_code, e.language, e.quantity) for c in world.persistence.load_collection("Main.json").cards for v in c.variants for e in v.entries}
    assert found >= {("GAM-DE050", "DE", 1), ("GAM-DE051", "DE", 2), ("GAM-EN051", "EN", 3), ("GAM-DE052", "DE", 4)} and len(found) == 7
    changes = [c for c in world.repair.detail(world.repair.repairs()[0]["id"])["changes"] if c["kind"] == "owned" and isinstance(c["before"], dict)]
    assert sorted((c["before"]["set_code"], c["before"]["language"], c["after"]["set_code"], c["after"]["language"]) for c in changes) == [
        ("GAM-DE052", "EN", "GAM-DE052", "DE"), ("GAM-EN051", "DE", "GAM-DE051", "DE")]
    run(world.updates.answers.undo(done["undo_id"]))
    assert world.owned() == before


def test_a_language_that_shall_stay_is_not_asked_again(world):  # noqa: F811
    _lists(world, *_regions((50,)))
    world.own(_stack("GAM-EN050", "Super Rare", 1))
    world.go()
    run(world.repair.answer([{"topic": "other_code:DE", "decision": "keep"}]))
    world.go()
    assert world.topics() == {} and world.owned() == {("GAM-EN050", "Super Rare", 1)}


@pytest.mark.parametrize("undone", [False, True])
def test_what_names_a_copy_goes_to_the_right_card_with_it(swapped, monkeypatch, undone):
    """Its purchase, its prices and the scans that wait, and back again with the undo."""
    old, new = (generate_variant_id(n, "GAM-DE060", "Super Rare", n) for n in (1, 2))
    swapped.own_named(_stack("GAM-DE060", "Super Rare", 3))
    _update_only(swapped, monkeypatch)
    shop = ledger_tests.start(swapped)
    ledger_tests.deal(shop, vid=old, code="GAM-DE060")
    prices = PriceHistoryStore(str(shop.data / "prices" / "price_history.json"), "none", "none")
    prices.add_points([{"source": "manual", "currency": "EUR", "price": 2.0, "observed_at": "2026-11-01", "subject": {"kind": "variant", "card_id": 1, "variant_id": old}}])
    waiting = ReviewQueueService(str(shop.data / "review_queue.json"))
    waiting.enqueue_scan_result({"card_id": 1, "name": swapped.names[1], "set_code": "GAM-DE060", "rarity": "Super Rare", "image_id": 1, "variant_id": old, "ambiguity_flag": True,
                                 "candidates": [{"card_id": 1, "name": swapped.names[1], "set_code": "GAM-DE060", "rarity": "Super Rare", "variant_id": old, "score": 90}]})
    waiting.save()

    def named():
        (lot,) = [lot for lot in shop.ledger.book().lots.values() if lot.remaining]
        (series,) = prices.series().values()
        row = waiting.list_items()[0]
        return (lot.item.key, lot.remaining), (series["subject"]["card_id"], series["subject"]["variant_id"]), (row.candidates[0].card_id, row.candidates[0].variant_id)

    before = named()
    assert before == ((f"1/{old}", 3), ("1", old), (1, old))
    run(shop.repair.run(["en"]))
    assert named() == ((f"2/{new}", 3), ("2", new), (2, new)) and list(swapped.cards()) == [(2, swapped.names[1], "GAM-DE060", 2, True)]
    if undone:
        assert run(shop.repair.undo(shop.repair.repairs()[0]["id"]))["kept"] == [] and named() == before


def test_one_is_taken_out_and_gets_the_other_answer(world):  # noqa: F811
    _lists(world, *_regions((50, 51)))
    world.own(_stack("GAM-EN050", "Super Rare", 1), _stack("GAM-EN051", "Super Rare", 2))
    world.go()
    (group,) = world.repair.status()["groups"]
    one, other = sorted(group["entries"], key=lambda q: q["current"]["set_code"])
    run(world.repair.answer([{"topic": group["topic"], "decision": "fix", "ids": [one["id"]], "choice": 1}]))
    run(world.repair.answer([{"topic": group["topic"], "decision": "fix", "ids": [other["id"]]}]))
    found = {(v.set_code, e.language) for c in world.persistence.load_collection("Main.json").cards for v in c.variants for e in v.entries}
    assert found == {("GAM-EN050", "EN"), ("GAM-DE051", "DE")} and world.topics() == {}


@pytest.mark.parametrize("how", ["in the collection", "in the collection, before", "in the old scan page", "in the scan page", "two German codes"])
def test_without_clear_evidence_nothing_is_suggested(world, how):  # noqa: F811
    log, copy = world.operations.changelog, {**_data(("GAM-DE050", "Super Rare")), "language": "DE"}
    english = {**copy, "language": "EN"}
    if how == "in the collection":
        log.log_batch_change("Main.json", "Changed", [{"action": action, "quantity": 1, "card_data": data} for action, data in (("REMOVE", copy), ("ADD", english))])
    elif how == "in the collection, before":
        log.log_batch_change("Main.json", "Bulk Updated 1 stacks", [{"action": "UPDATE", "quantity": 1, "card_data": english, "old_data": copy}])
    elif how == "in the old scan page":
        log.log_change("scan_temp", "ADD", english, 1)
        log.log_change("scan_temp", "REMOVE", copy, 1)
    elif how == "in the scan page":
        with audit.batch("change scan"):
            audit.record("scan_session", "s", "change", before={"1": copy}, after={"1": english})
    if how == "two German codes":
        _lists(world, *_regions((50,)), ("GAM-G050", "DE", ["Super Rare"]))
        world.own(_stack("GAM-EN050", "Super Rare", 1))
    else:
        _lists(world, *_regions((50,)))
        world.own(_stack("GAM-DE050", "Super Rare", 1, language="EN"))
    world.go()
    (group,) = world.repair.status()["groups"]
    assert group["topic"] == "language" and not group["entries"][0]["suggested"]


@pytest.mark.parametrize("limit, is_held", [("OWNED_AT_MOST", False), ("BACKED_AT_MOST", True)])
def test_what_three_sources_back_and_texts_have_a_limit_of_their_own(world, monkeypatch, limit, is_held):  # noqa: F811
    assert (catalog_repair.OWNED_AT_MOST, catalog_repair.BACKED_AT_MOST) == (25, 100)
    _sources(world)
    _entered(world, "added")
    monkeypatch.setitem(world.web.cards["en"][0], "race", "Dragon")
    _yugipedia(monkeypatch, c1={"race": "Dragon"})
    _old_values(world, c1={"race": "Fiend"})
    monkeypatch.setattr(catalog_repair, limit, 0)
    world.go()
    assert list(world.topics()) == (["many"] if is_held else [])
    assert world.owned() == {(*(WRONG if is_held else RIGHT), 2)} and _view(world)[1].race == ("Fiend" if is_held else "Dragon")
    if is_held:
        assert "2 corrections" == world.repair.status()["groups"][0]["entries"][0]["name"]
        run(world.repair.answer([{"topic": "many", "decision": "fix"}]))
        assert world.owned() == {(*RIGHT, 2)} and _view(world)[1].race == "Dragon"


# several versions of one card in one language ------------------------------------------------

BOTH = [(f"GAM-{form}{number:03}", region, [rarity]) for number in (50, 51) for form, region, rarity in (
    ("", "NA", "Super Rare"), ("E", "EU", "Super Rare"), ("EN", "EN", "Rare"), ("G", "DE", "Super Rare"), ("DE", "DE", "Rare"))]


def _codes_owned(world):  # noqa: F811
    return {(v.set_code, v.rarity, e.language) for c in world.persistence.load_collection("Main.json").cards for v in c.variants for e in v.entries}


def test_the_versions_of_an_old_set_stay_apart(world):  # noqa: F811
    """G is a German code like DE, and E, EN and no letters are English ones. None becomes another, nor takes its rarity."""
    _lists(world, *BOTH)
    mine = [("GAM-G050", "DE"), ("GAM-DE050", "DE"), ("GAM-050", "EN"), ("GAM-E050", "EN"), ("GAM-EN050", "EN")]
    world.own(*[_stack(code, "Rare" if code[4:6] in ("DE", "EN") else "Super Rare", 1, language=language) for code, language in mine])
    before = _codes_owned(world)
    world.go()
    assert _codes_owned(world) == before and len(before) == 5 and world.topics() == {}


@pytest.mark.parametrize("code, language", [("GAM-G052", "DE"), ("GAM-DE053", "DE"), ("GAM-052", "EN"), ("GAM-E052", "EN"), ("GAM-EN053", "EN")])
def test_a_version_that_the_list_lacks_becomes_no_other_and_is_no_question(world, code, language):  # noqa: F811
    here = [("GAM-DE052", "DE"), ("GAM-EN052", "EN"), ("GAM-G053", "DE"), ("GAM-E053", "EU"), ("GAM-053", "NA")]
    _lists(world, *BOTH, *[(one, region, ["Super Rare"]) for one, region in here])
    world.own(_stack(code, "Super Rare", 1, language=language))
    world.go()
    assert _codes_owned(world) == {(code, "Super Rare", language)} and world.topics() == {}


@pytest.mark.parametrize("sign", ["GAM-E050", "GAM-050"])
def test_without_the_list_with_g_a_g_waits_as_one_question_for_the_set(world, sign):  # noqa: F811
    """One letter or none in any code says that the set is old; the list that is missing cannot say it."""
    _lists(world, *_regions((50, 51)), (sign, "EN", ["Super Rare"]), ("GAM-051", "EN", ["Super Rare"]))
    world.own(_stack("GAM-G050", "Super Rare", 1), _stack("GAM-G051", "Super Rare", 2))
    world.go()
    mine = {("GAM-G050", "Super Rare", "DE"), ("GAM-G051", "Super Rare", "DE")}
    (group,) = world.repair.status()["groups"]
    assert _codes_owned(world) == mine and (group["topic"], group["title"], group["quiet"], len(group["entries"])) == ("version:GAM", "Old or new code in GAM", False, 2)
    assert [[o["set_code"] for o in q["options"]] for q in group["entries"]] == [["GAM-DE051"], ["GAM-DE050"]] and not group["entries"][0]["suggested"]
    run(world.repair.answer([{"topic": group["topic"], "decision": "fix", "ids": [group["entries"][1]["id"]]}]))
    assert _codes_owned(world) == {("GAM-DE050", "Super Rare", "DE"), ("GAM-G051", "Super Rare", "DE")}
    world.own(_stack("GAM-DE050", "Super Rare", 1), _stack("GAM-G050", "Super Rare", 1, storage_location="Other"))
    world.go()  # the same printing once more
    assert ("GAM-G050", "Super Rare", "DE") in _codes_owned(world) and list(world.topics()) == ["version:GAM"]


@pytest.mark.parametrize("voices", [1, 3])
def test_not_even_three_sources_turn_a_g_of_an_old_set_into_de(world, voices):  # noqa: F811
    _sources(world, voices)
    _lists(world, *_regions((50, 51)), ("GAM-050", "EN", ["Super Rare"]))
    _shop(world, ("GAM-DE051", "First Dragon", "Super Rare"))
    world.own(_stack("GAM-G051", "Super Rare", 1))
    world.go()
    assert _codes_owned(world) == {("GAM-G051", "Super Rare", "DE")}


@pytest.mark.parametrize("rows, code, language", [
    ((("GAM-039", "EN"), ("GAM-E039", "EN"), ("GAM-G039", "DE"), ("GAM-A039", "AU")), "GAM-EN039", "EN"),
    ((("GAM-EN050", "EN"), ("GAM-A039", "AU")), "GAM-EN039", "EN"),
    ((("GAM-G039", "DE"), ("GAM-A039", "AU")), "GAM-G039", "EN")])
def test_an_asian_print_is_never_offered(world, rows, code, language):  # noqa: F811
    _lists(world, *[(one, region, ["Super Rare"]) for one, region in rows])
    world.own(_stack(code, "Super Rare", 1, language=language))
    world.go()
    shown = [o["set_code"] for group in world.repair.status()["groups"] for q in group["entries"] for o in q["options"]]
    assert "GAM-A039" not in shown and (code == "GAM-G039" or shown == [])


@pytest.mark.parametrize("form", ["G", "DE"])
def test_the_one_german_code_is_suggested_whichever_it_is(world, form):  # noqa: F811
    _lists(world, ("GAM-050", "NA", ["Super Rare"]), (f"GAM-{form}050", "DE", ["Super Rare"]))
    world.own(_stack("GAM-050", "Super Rare", 1))
    world.go()
    (group,) = world.repair.status()["groups"]
    assert group["topic"] == "other_code:DE" and _codes_owned(world) == {("GAM-050", "Super Rare", "DE")}  # not without a press
    run(world.repair.answer([{"topic": group["topic"], "decision": "fix"}]))
    assert _codes_owned(world) == {(f"GAM-{form}050", "Super Rare", "DE")}


def test_of_two_german_codes_none_is_suggested_and_a_g_code_only_gets_its_language(world):  # noqa: F811
    _lists(world, *BOTH)
    world.own(_stack("GAM-050", "Super Rare", 1), _stack("GAM-G051", "Super Rare", 1, language="EN"))
    world.go()
    groups = {group["topic"]: group["entries"] for group in world.repair.status()["groups"]}
    (open_one,), (german,) = groups["language"], groups["other_language:DE"]
    assert [o["set_code"] for o in open_one["options"]] == ["GAM-DE050", "GAM-G050", "GAM-050"] and not open_one["suggested"]
    assert german["options"][0] == {"set_code": "GAM-G051", "rarity": "Super Rare", "language": "DE"}
    done = run(world.repair.answer([{"topic": topic, "decision": "fix"} for topic in groups]))
    assert done["answered"] == 1 and [one["id"] for one in done["skipped"]] == [open_one["id"]]
    assert _codes_owned(world) == {("GAM-050", "Super Rare", "DE"), ("GAM-G051", "Super Rare", "DE")}


# an answer is about the copies that were seen ------------------------------------------------


def _own_more(world, *stacks):  # noqa: F811
    """As the page adds them: into what is there."""
    held = world.persistence.load_collection("Main.json")
    for card, variant in stacks:
        there = next(c for c in held.cards if c.card_id == card)
        same = next((v for v in there.variants if v.variant_id == variant["variant_id"]), None)
        same.entries.extend(CollectionEntry(**e) for e in variant["entries"]) if same else there.variants.append(CollectionVariant(**variant))
    world.persistence.save_collection(held, "Main.json")


def _press(world, decision="fix"):  # noqa: F811
    return [{"topic": group["topic"], "decision": decision, "ids": [q["id"] for q in group["entries"]]} for group in world.repair.status()["groups"]]


def _languages(world):  # noqa: F811
    return sorted((v.set_code, e.language, e.storage_location, e.quantity) for c in world.persistence.load_collection("Main.json").cards for v in c.variants for e in v.entries)


CASES = {"the code": (("GAM-050", "DE"), ("GAM-G050", "DE")), "the language": (("GAM-G050", "EN"), ("GAM-G050", "DE"))}
ONLY_G = [("GAM-050", "EN", ["Super Rare"]), ("GAM-G050", "DE", ["Super Rare"])]


@pytest.mark.parametrize("wrong, right", CASES.values(), ids=CASES)
@pytest.mark.parametrize("place", ["Box", "Other"])
@pytest.mark.parametrize("press", ["fix", "keep"])
def test_an_answer_does_not_count_for_copies_that_come_later(world, wrong, right, place, press):  # noqa: F811
    _lists(world, *ONLY_G)
    world.own(_stack(wrong[0], "Super Rare", 1, language=wrong[1]))
    world.go()
    run(world.updates.answers.about_repair(_press(world, press)))
    first = (*(right if press == "fix" else wrong), "Box", 1)
    assert _languages(world) == [first] and world.topics() == {}
    _own_more(world, _stack(wrong[0], "Super Rare", 1, language=wrong[1], storage_location=place, **({} if press == "fix" else {"scanned_at": None})))
    later = sorted([first, (*wrong, place, 1)])
    for _ in range(2):
        run(world.repair.run(["en"], again=True))
        assert _languages(world) == later
        (group,) = world.repair.status()["groups"]
        assert group["quiet"] and [q["copies"] for q in group["entries"]] == [1]
    run(world.updates.answers.about_repair(_press(world)))
    assert ("GAM-G050", "DE", place) in {row[:3] for row in _languages(world)} and world.topics() == {}


@pytest.mark.parametrize("wrong, right", CASES.values(), ids=CASES)
@pytest.mark.parametrize("how, answered, left", [("another box", 1, 1), ("the same stack", 0, 3), ("another box, looked at", 0, 2)])
def test_what_comes_while_the_list_is_open_is_not_answered(world, wrong, right, how, answered, left):  # noqa: F811
    _lists(world, *ONLY_G)
    world.own(_stack(wrong[0], "Super Rare", 1, language=wrong[1]))
    world.go()
    press = _press(world)
    if how == "the same stack":
        world.own(_stack(wrong[0], "Super Rare", 3, language=wrong[1]))
    else:
        _own_more(world, _stack(wrong[0], "Super Rare", 1, language=wrong[1], storage_location="Other"))
    if "looked at" in how:
        world.go()
    done = run(world.updates.answers.about_repair(press))
    assert (done["answered"], done["corrected"], len(done["skipped"])) == (answered, answered, 1 - answered)
    assert (done["undo_id"] is None) == (not answered)
    found = _languages(world)
    assert sum(row[3] for row in found if row[:2] == wrong) == left and sum(row[3] for row in found if row[:2] == right) == answered
    (group,) = world.repair.status()["groups"]
    assert group["copies"] == left
    if answered:
        run(world.updates.answers.undo(done["undo_id"]))
        assert {row[:2] for row in _languages(world)} == {wrong} and world.repair.status()["groups"][0]["copies"] == 2


def test_an_answer_that_waits_counts_only_for_the_seen_copies_too(world):  # noqa: F811
    _lists(world, *ONLY_G)
    world.own(_stack("GAM-050", "Super Rare", 1))
    world.go()
    press = _press(world)
    assert world.repair._busy.acquire(blocking=False)
    try:
        assert run(world.updates.answers.about_repair(press))["waiting"]
    finally:
        world.repair._busy.release()
    _own_more(world, _stack("GAM-050", "Super Rare", 1, storage_location="Other"))
    world.go()
    assert _languages(world) == [("GAM-050", "DE", "Other", 1), ("GAM-G050", "DE", "Box", 1)] and world.topics().keys() == {"other_code:DE"}


@pytest.mark.parametrize("wrong, right", CASES.values(), ids=CASES)
def test_after_a_stop_an_answer_is_not_carried_out_twice(world, monkeypatch, wrong, right):  # noqa: F811
    """The other collection still gets it; the one that was done does not get it again for the same stack."""
    _lists(world, *ONLY_G)
    for name in ("Main.json", "Other.json"):
        world.own(_stack(wrong[0], "Super Rare", 1, language=wrong[1]), name=name)
    world.go()
    real = world.repair._collection

    def stop(filename, *args):
        if filename == "Other.json":
            raise KeyboardInterrupt
        return real(filename, *args)

    with monkeypatch.context() as patch:
        patch.setattr(world.repair, "_collection", stop)
        patch.setattr(world.repair, "_settle", lambda _: None)
        with pytest.raises(KeyboardInterrupt):
            run(world.updates.answers.about_repair(_press(world)))
    assert _languages(world) == [(*right, "Box", 1)]
    world.own(_stack(wrong[0], "Super Rare", 1, language=wrong[1]))
    run(world.repair.run(["en"]))
    assert _languages(world) == [(*wrong, "Box", 1)] and world.owned("Other.json") == {(right[0], "Super Rare", 1)}
    assert world.persistence.load_collection("Other.json").cards[0].variants[0].entries[0].language == right[1]
    assert [q["copies"] for group in world.repair.status()["groups"] for q in group["entries"]] == [1]


def test_a_copy_that_stays_as_it_is_may_be_moved(world):  # noqa: F811
    _lists(world, *ONLY_G)
    world.own(_stack("GAM-050", "Super Rare", 1))
    world.go()
    run(world.repair.answer(_press(world, "keep")))
    world.own(_stack("GAM-050", "Super Rare", 1, storage_location="Other"))
    world.go()
    assert world.topics() == {}
    world.own(_stack("GAM-G050", "Super Rare", 1))
    world.go()  # it is gone
    world.own(_stack("GAM-050", "Super Rare", 1, storage_location="Other"))
    world.go()
    assert world.topics().keys() == {"other_code:DE"}


def test_undo_on_the_page_of_changes_leaves_the_copies_and_does_not_ask_again(world):  # noqa: F811
    _lists(world, *ONLY_G)
    world.own(_stack("GAM-050", "Super Rare", 1))
    world.go()
    run(world.updates.answers.about_repair(_press(world)))
    assert run(world.repair.undo(world.repair.repairs()[0]["id"]))["kept"] == []
    world.go()
    assert _languages(world) == [("GAM-050", "DE", "Box", 1)] and world.topics() == {}


def test_a_copy_with_a_purchase_is_asked_about_again_with_the_one_that_came(world, monkeypatch):  # noqa: F811
    """The purchase could not follow a part of the copies, so nothing is done with the old answer, and it says so."""
    _lists(world, *ONLY_G)
    world.own(_stack("GAM-050", "Super Rare", 1))
    world.go()
    press = _press(world)
    vid = generate_variant_id(1, "GAM-050", "Super Rare", 1)
    monkeypatch.setattr(world.repair, "_references", lambda *_: {vid})
    _own_more(world, _stack("GAM-050", "Super Rare", 1, storage_location="Other"))
    done = run(world.updates.answers.about_repair(press))
    assert (done["answered"], done["corrected"], len(done["skipped"])) == (0, 0, 1) and {row[0] for row in _languages(world)} == {"GAM-050"}
    assert [q["copies"] for group in world.repair.status()["groups"] for q in group["entries"]] == [2]
    assert run(world.updates.answers.about_repair(_press(world)))["corrected"] == 1 and {row[0] for row in _languages(world)} == {"GAM-G050"}
