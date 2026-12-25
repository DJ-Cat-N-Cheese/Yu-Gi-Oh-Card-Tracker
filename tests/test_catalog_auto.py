"""Automatic catalog updates: what they add, what they leave alone, guard, undo."""

import asyncio
import copy
import gzip
import json
import os
import random
import sys
import time
from types import SimpleNamespace

import pytest

import src.services.catalog_updates as cu
import src.services.ygo_api as ygo_api
from src.core.audit import audit
from src.core.models import Collection, CollectionCard, CollectionVariant
from src.services import catalog_auto, catalog_overlay
from src.services.catalog_base import Packed
from src.services.catalog_printings import CardIndex, PrintingStore, region_of
from src.services.catalog_updates import CatalogUpdates, UpdateRefused
from src.services.sources import SourceClient, SourceStore, Unreadable
from src.services.yugipedia_sets import Row
from tests.test_catalog_base import SETS, UPSTREAM, _base, _card, _normal, _reloaded, _Response, _view, run
from tests.test_sources import ok, settings

TODAY = "2026-12-22"
GAMMA = [{"set_name": name, "set_code": code, "num_of_cards": 5, "tcg_date": day} for name, code, day in (
    ("Gamma", "GAM", "2003-01-01"), ("Delta", "DEL", "2003-01-01"), ("Epsilon", "EPS", "2026-12-01"),
    ("Future", "FUT", "2027-02-01"), ("Undated", "UND", None))]


class Web:
    """YGOPRODeck: version, set list, cards."""

    def __init__(self, cards):
        self.cards, self.version, self.calls = {"en": cards}, 1, []

    async def __call__(self, url, params, headers):
        self.calls.append(url.rsplit("/", 1)[1])
        if url.endswith("checkDBVer.php"):
            return ok([{"database_version": str(self.version)}])
        if url.endswith("cardsets.php"):
            return ok(SETS + GAMMA)
        return ok({"data": self.cards[(params or {}).get("language", "en")]})


@pytest.fixture
def env(tmp_path, monkeypatch, request):
    audit.set_directory(str(tmp_path / "audit"))
    if "world" in request.fixturenames:  # the repair: a code without letters would make this an old set
        monkeypatch.setattr(sys.modules[__name__], "UPSTREAM", json.loads(json.dumps(UPSTREAM).replace("GAM-001", "GAM-EN001")))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ygo_api, "DB_DIR", str(tmp_path / "db"))
    monkeypatch.setattr(ygo_api, "SETS_FILE", str(tmp_path / "db" / "sets.json"))
    service = ygo_api.YugiohService()
    monkeypatch.setattr(ygo_api.requests, "get", lambda url, **_: _Response(
        SETS + GAMMA if url == ygo_api.SETS_API_URL else {"data": UPSTREAM}))
    run(service.fetch_card_database("en"))

    async def sleep(_):
        pass

    web = Web(copy.deepcopy(UPSTREAM))
    client = SourceClient(SourceStore(str(tmp_path / "sources")), settings(), web, sleep)
    updates = CatalogUpdates(client, service, PrintingStore(str(tmp_path / "catalog")), lambda: TODAY)
    owned = SimpleNamespace(cards=set(), printings=cu.Owned())
    monkeypatch.setattr(updates, "_references", lambda: (owned.cards, owned.printings))
    monkeypatch.setattr(updates, "printings_in_collections", lambda: owned.printings)
    e = SimpleNamespace(service=service, web=web, updates=updates, owned=owned, store=updates.store, tmp=tmp_path)

    def go(cards=None, **kwargs):
        if cards is not None:
            web.cards["en"] = cards
        web.version += 1
        return run(updates.run(**kwargs))

    e.go = go
    go()  # the first run: nothing new, remembers the download
    yield e
    audit.set_directory(None)


def _changed(**by_id):
    cards = copy.deepcopy(UPSTREAM)
    for key, change in by_id.items():
        change(cards[int(key[1:]) - 1])
    return cards


def _add(name, code, rarity):
    return lambda c: c["card_sets"].append({"set_name": name, "set_code": code, "set_rarity": rarity, "set_price": "2"})


def _codes(service, card_id):
    return {(s["set_code"], s["set_rarity"]) for s in _view(service)[card_id]["card_sets"]}


def _reasons(store):
    return {(i["card_id"], i["kind"]): i["reason"] for i in store.review()["items"]}


def _asked(env, *questions, languages=("en",)):
    """Questions (card, set code) that an earlier version left. They can be answered until the next update."""
    for language in languages:
        env.store.save_review(language, [{
            "id": f"{language}-{code}", "group": code, "kind": "printing", "language": language, "card_id": card, "name": UPSTREAM[card - 1]["name"],
            "reason": "release date unknown", "seen": TODAY, "set_code": code, "set_name": "Undated", "rarity": "Common", "image_id": card}
            for card, code in questions])


def _left(env):
    """What was not taken over because the sources do not agree: set code -> reason."""
    return {one["set_code"]: one["reason"] for one in env.store.left_out() if one["why"] == "not_confirmed"}


def _shop(env, *products):
    """What TCGplayer sells: (set code, name, rarity)."""
    env.updates.client.store.write("tcgplayer_products", json.dumps(
        {"products": [[n, 1, name, code, rarity] for n, (code, name, rarity) in enumerate(products)]}).encode())


def _rows(env, *rows):
    """Put Yugipedia rows in place: (code, card, rarities, released[, number of artworks])."""
    data = [Row(code, card, tuple(rarities), arts[0] if arts else None, False, "Gamma", region_of(code or ""), released)
            for code, card, rarities, released, *arts in rows]
    cu.yugipedia_sets.printings = lambda _: data
    changed = getattr(env, "lists", 0) + 1
    env.lists = changed
    cu.write_json(env.store.path("lists"), {"changed_at": str(changed)})


@pytest.fixture(autouse=True)
def _restore_rows():
    real = cu.yugipedia_sets.printings
    yield
    cu.yugipedia_sets.printings = real


def test_new_cards_and_printings_arrive_and_old_ids_stay(env):
    before = _view(env.service)
    result = env.go(_changed(c1=_add("Epsilon", "EPS-EN001", "Secret Rare")) + [
        _card(9, "Ninth Knight", [("Epsilon", "EPS-EN009", "Common")])])
    assert result["languages"]["en"]["cards"] == 1 and result["changed"] == 2
    assert ("EPS-EN001", "Secret Rare") in _codes(env.service, 1) and _codes(env.service, 9) == {("EPS-EN009", "Common")}
    now = _reloaded(env.service)
    for cid, card in before.items():
        old = {s["variant_id"]: s["set_code"] for s in card["card_sets"]}
        assert old.items() <= {s["variant_id"]: s["set_code"] for s in now[cid]["card_sets"]}.items()
    assert env.store.lookup("eps-en001")["rarities"]["Secret Rare"]["status"] == "one source"
    batch = [x for x in audit.iter_entries() if (x.get("operation") or "").startswith("Automatic catalog")]
    assert batch and len({x["correlation_id"] for x in batch}) == 1


def test_nothing_is_downloaded_twice_for_one_version(env):
    env.web.calls.clear()
    assert run(env.updates.run())["languages"] == {}
    assert env.web.calls == ["checkDBVer.php"]


def test_doubtful_printings_are_listed_or_announced_but_not_added(env):
    env.go(_changed(c1=_add("Future", "FUT-EN001", "Common"), c2=_add("Undated", "UND-EN001", "Common"),
                    c3=_add("Epsilon", "EPS-EN003", "New")))
    assert _normal(_view(env.service)) == _normal(_reloaded(env.service))
    assert not {c for i in (1, 2, 3) for c, _ in _codes(env.service, i)} & {"FUT-EN001", "UND-EN001", "EPS-EN003"}
    assert [(a["set_code"], a["reason"]) for a in env.store.announced()] == [("FUT-EN001", "released 2027-02-01")]
    assert _reasons(env.store) == {} and _left(env) == {"UND-EN001": "release date unknown"}
    assert {(one["why"], one["card_id"], one["set_code"], one["rarity"]) for one in env.store.left_out()} == {
        ("not_confirmed", 2, "UND-EN001", "Common"), ("no_rarity", 3, "EPS-EN003", "New"), ("announced", 1, "FUT-EN001", "Common")}


def test_an_announced_printing_joins_on_its_release_day(env):
    cards = _changed(c1=_add("Future", "FUT-EN001", "Common"))
    env.go(cards)
    env.updates.today = lambda: "2027-02-01"
    run(env.updates.run())  # same version, another day
    assert ("FUT-EN001", "Common") in _codes(env.service, 1) and env.store.announced() == []


def test_yugipedia_confirms_adds_or_contradicts(env):
    _rows(env, ("GAM-EN001", "First Dragon", ["Common"], "2003-01-01"),  # only here: added
          ("EPS-EN001", "First Dragon", ["Common"], "2026-12-01"),  # the other source says Ultra Rare: the first of the two counts
          ("GAM-001", "First Dragon", ["Rare"], "2003-01-01"),  # this code is card 2's
          ("GAM-DE001", "First Dragon", ["Common"], None), ("GAM-EN002", "Unknown Being", ["Common"], "2003-01-01"),
          (None, "Third Imp", [], None))
    env.go(_changed(c1=_add("Epsilon", "EPS-EN001", "Ultra Rare")))
    codes = {c for c, _ in _codes(env.service, 1)}
    assert "GAM-EN001" in codes and not codes & {"GAM-001", "GAM-DE001"}
    assert {rarity for code, rarity in _codes(env.service, 1) if code == "EPS-EN001"} == {"Common"}
    assert env.store.lookup("GAM-DE001")["card_id"] == 1  # regional codes are kept in the side file
    assert "only YGOPRODeck lists this rarity" in _left(env)["EPS-EN001"] and _reasons(env.store) == {}
    assert any(a["name"] == "Third Imp" and a["set_code"] is None for a in env.store.announced())


def test_a_dropped_printing_or_card_stays(env, monkeypatch):
    monkeypatch.setattr("src.services.sources.MAX_SHRINK", 1)
    before = _normal(_view(env.service))
    cards = _changed(c1=lambda c: c["card_sets"].pop())
    env.go(cards)
    assert _normal(_view(env.service)) == before


def test_texts_follow_the_source_only_where_nobody_changed_them(env):
    run(env.service.update_card_fields(1, {"desc": "Mine"}))
    env.go(_changed(c1=lambda c: c.update(desc="Errata"), c2=lambda c: c.update(desc="Errata", name="Renamed", atk=9)))
    view = _view(env.service)
    assert view[1]["desc"] == "Mine" and view[2]["desc"] == "Errata" and view[2]["name"] == "Second Mage"
    assert "atk" not in view[2] or view[2]["atk"] != 9
    assert {i["field"] for i in env.store.review()["items"]} == {"name", "atk"}
    assert run(env.service.forget_card_edits(1)) and _view(env.service)[1]["desc"] == "Original text."


def test_local_edits_and_deletions_win(env):
    view = _view(env.service)
    vid = view[1]["card_sets"][0]["variant_id"]
    run(env.service.update_card_variant(1, vid, "ALP-EN001", "Secret Rare", 1))
    run(env.service.delete_card_variant(2, view[2]["card_sets"][1]["variant_id"]))
    run(env.service.add_card_variant(3, "Epsilon", "EPS-EN003", "Common", image_id=3))
    run(env.service.delete_card(3))
    run(env.service.create_custom_card({"id": 900000001, "name": "House Card", "type": "Spell Card"}))
    shown = _normal(_view(env.service))
    env.go(_changed(c1=_add("Alpha", "ALP-EN001", "Secret Rare"), c3=_add("Epsilon", "EPS-EN003", "Common"))
           + [_card(900000001, "Somebody", [("Epsilon", "EPS-EN007", "Common")])])
    assert _normal(_view(env.service)) == shown == _normal(_reloaded(env.service))


def test_undo_restores_the_base_and_the_same_change_does_not_return(env):
    before = _base(env.service)
    cards = _changed(c1=_add("Epsilon", "EPS-EN001", "Secret Rare"), c2=lambda c: c.update(desc="Errata")) + [
        _card(9, "Ninth Knight", [("Epsilon", "EPS-EN009", "Common")])]
    update_id = env.go(cards)["languages"]["en"]["update_id"]
    assert run(env.updates.undo(update_id)) == {"id": update_id, "reverted": 3, "kept": [], "languages": ["en"]}
    assert _base(env.service) == before and _normal(_view(env.service)) == _normal(_reloaded(env.service))
    with pytest.raises(UpdateRefused):
        run(env.updates.undo(update_id))
    env.go(cards)
    assert _base(env.service) == before


def test_undo_keeps_what_is_in_use_or_changed_since(env):
    update_id = env.go(_changed(c1=_add("Epsilon", "EPS-EN001", "Secret Rare"), c3=_add("Epsilon", "EPS-EN003", "Common"))
                       + [_card(9, "Ninth", [("Epsilon", "EPS-EN009", "Common")]),
                          _card(10, "Tenth", [("Epsilon", "EPS-EN010", "Common")])])["languages"]["en"]["update_id"]
    new = next(s for s in _view(env.service)[1]["card_sets"] if s["set_code"] == "EPS-EN001")
    env.owned.printings.ids.add(new["variant_id"])
    env.owned.cards.add(9)
    run(env.service.update_card_fields(10, {"desc": "Mine"}))
    result = run(env.updates.undo(update_id))
    assert {k["card_id"] for k in result["kept"]} == {1, 9, 10} and result["reverted"] == 1
    view = _reloaded(env.service)
    assert {9, 10} <= set(view) and ("EPS-EN001", "Secret Rare") in _codes(env.service, 1)
    assert "EPS-EN003" not in {c for c, _ in _codes(env.service, 3)}


def test_references_read_collections_and_decks_and_fail_loudly(env, monkeypatch, tmp_path):
    collection = Collection(name="x", cards=[CollectionCard(card_id=7, name="n", variants=[
        CollectionVariant(variant_id="v7", set_code="A-1", rarity="Common")])])
    decks = tmp_path / "decks" / "sub"
    decks.mkdir(parents=True)
    (decks / "a.ydk").write_text("#main\n42\n42\n!side\n43")
    fake = SimpleNamespace(list_collections=lambda: ["x.json"], load_collection=lambda _: collection,
                           decks_dir=str(tmp_path / "decks"))
    monkeypatch.setattr(cu, "persistence", fake)
    cards, printings = CatalogUpdates._references(env.updates)
    assert cards == {7, 42, 43} and printings.ids == {"v7"}
    assert printings.has(7, {"variant_id": "of the catalog", "set_code": "a-1", "set_rarity": "Common"})

    def broken(_):
        raise ValueError("damaged")

    fake.load_collection = broken
    with pytest.raises(ValueError):
        CatalogUpdates._references(env.updates)


def test_a_dry_run_writes_nothing(env):
    files = {p: p.read_bytes() for p in env.tmp.rglob("*") if p.is_file() and "status" not in p.name}
    result = env.go(_changed(c1=_add("Epsilon", "EPS-EN001", "Secret Rare")), dry_run=True)
    assert result["languages"]["en"]["counts"]["printings"] == 1
    after = {p: p.read_bytes() for p in env.tmp.rglob("*") if p.is_file() and "status" not in p.name}
    assert {p for p in after if after[p] != files.get(p)} <= {p for p in after if "set" in p.name}


def test_the_first_update_keeps_a_copy_of_the_untouched_file(env):
    before = open(env.service._get_db_file("en"), "rb").read()
    env.go(_changed(c1=_add("Epsilon", "EPS-EN001", "Secret Rare")))
    env.go(_changed(c1=_add("Epsilon", "EPS-EN002", "Secret Rare")))
    with gzip.open(env.tmp / "catalog" / "backup" / "card_db.json.gz") as handle:
        assert handle.read() == before


@pytest.mark.parametrize("damage", ["overlay", "unmigrated", "raced"])
def test_an_update_that_cannot_be_safe_changes_nothing(env, monkeypatch, damage):
    run(env.service.update_card_fields(1, {"desc": "Mine"}))
    path = env.service._get_db_file("en")
    before = open(path, "rb").read()
    if damage == "overlay":
        with open(ygo_api.overlay_path(), "w", encoding="utf-8") as handle:
            handle.write("{broken")
        os.remove(env.service.overlay.last_good_path)  # with it the update goes on
    elif damage == "unmigrated":
        monkeypatch.setattr(env.service, "_is_migrated", lambda _: False)
    else:
        original = env.updates._plan

        def plan(*args):  # another program touches the file whenever a plan is ready
            os.utime(path, ns=(1, time.time_ns()))
            return original(*args)

        monkeypatch.setattr(env.updates, "_plan", plan)
    with pytest.raises(Exception):
        env.go(_changed(c1=_add("Epsilon", "EPS-EN001", "Secret Rare")))
    assert open(path, "rb").read() == before


def test_review_items_can_be_accepted_or_dismissed_for_good(env):
    cards = _changed(c2=_add("Epsilon", "EPS-EN002", "Common"), c3=_add("Epsilon", "EPS-EN003", "Common"))
    _asked(env, (2, "UND-EN001"), (3, "UND-EN003"))
    items = {i["card_id"]: i["id"] for i in env.store.review()["items"]}
    assert run(env.updates.accept([items[2]]))["applied"] == 1
    env.store.decide([items[3]], "dismissed", TODAY)
    assert env.store.review()["items"] == [] and ("UND-EN001", "Common") in _codes(env.service, 2)
    env.go(cards)
    assert env.store.review()["items"] == []
    assert not run(env.service.baked_edits())["total"]  # the owner's decision went into the overlay


@pytest.mark.parametrize("seed", range(12))
def test_random_edits_and_updates_keep_every_promise(env, seed):
    """Edits by the owner and changing sources in any order: ids stay, edits stay, undo never removes what is used."""
    rng = random.Random(seed)
    cards = copy.deepcopy(UPSTREAM)
    held, texts, ids = {}, {}, []
    for step in range(20):
        view = _view(env.service)
        for card in view.values():
            for s in card["card_sets"]:
                if rng.random() < 0.3:
                    held.setdefault((card["id"], s["variant_id"]), True)
                    env.owned.printings.ids.add(s["variant_id"])
                    env.owned.cards.add(card["id"])
        action = rng.choice(["source", "source", "edit", "rarity", "add", "delete", "undo", "rename", "restart"])
        cid = rng.choice(sorted(view))
        if action == "source":
            card = rng.choice(cards)
            _add(*rng.choice([("Epsilon", f"EPS-EN{rng.randint(1, 5):03d}", rng.choice(["Rare", "Common", "2"])),
                              ("Alpha", "ALP-EN001", "Rare"), ("Future", "FUT-EN001", "Common")]))(card)
            if rng.random() < 0.3 and len(card["card_sets"]) > 1:
                card["card_sets"].pop(0)
            card["desc"] = f"source {step}"
            if rng.random() < 0.3:
                cards.append(_card(100 + step, f"New {step}", [("Epsilon", f"EPS-EN{50 + step:03d}", "Common")]))
            done = env.go(copy.deepcopy(cards))["languages"]["en"].get("update_id")
            ids += [done] if done else []
        elif action == "edit":
            texts[cid] = f"mine {step}"
            run(env.service.update_card_fields(cid, {"desc": texts[cid]}))
        elif action == "rarity" and view[cid]["card_sets"]:
            s = rng.choice(view[cid]["card_sets"])
            try:
                run(env.service.update_card_variant(cid, s["variant_id"], s["set_code"], rng.choice(["Rare", "Common"]), cid))
            except ygo_api.VariantConflict:
                pass
        elif action == "add":
            run(env.service.add_card_variant(cid, "Epsilon", f"EPS-EN{rng.randint(1, 5):03d}", "Rare", image_id=cid))
        elif action == "delete":
            free = [s for s in view[cid]["card_sets"] if (cid, s["variant_id"]) not in held]
            if free and len(view[cid]["card_sets"]) > 1:
                run(env.service.delete_card_variant(cid, free[0]["variant_id"]))
        elif action == "undo" and ids:
            run(env.updates.undo(ids.pop()))
        elif action == "rename":
            run(env.service.bulk_update_set_prefix("GAM", f"G{step}"))
        elif action == "restart":
            env.service._cards_cache.clear()
        now = _view(env.service)
        assert _normal(now) == _normal(_reloaded(env.service)), action
        assert set(held) <= {(c["id"], s["variant_id"]) for c in now.values() for s in c["card_sets"]}, action
        assert all(now[c]["desc"] == t for c, t in texts.items()), action
        assert run(env.service.baked_edits())["total"] == 0, action


def test_a_code_and_a_name_that_disagree_are_not_guessed():
    index = CardIndex([_card(1, "Alpha", [("S", "AAA-EN001", "Common")]), _card(2, "Beta", []), _card(3, "Beta", [])])
    assert index.find("AAA-EN001", "Alpha (card)") == (1, None)
    assert index.find("AAA-EN001", "Beta")[0] is None and index.find("BBB-EN001", "Beta")[0] is None
    assert index.find("BBB-DE001", "ALPHA") == (1, None) and index.find("AAA-EN001", "Gamma")[0] is None


def test_an_edit_during_the_planning_is_kept(env, monkeypatch):
    """Planning does not block the owner. What changed meanwhile is planned again before anything is written."""
    original, plans = env.updates._plan, []

    def plan(*args):
        if not plans:
            asyncio.run_coroutine_threadsafe(env.service.update_card_fields(1, {"desc": "Mine"}), plans_loop[0]).result(20)
        plans.append(1)
        return original(*args)

    plans_loop = []

    async def go():
        plans_loop.append(asyncio.get_running_loop())
        env.web.cards["en"] = _changed(c1=lambda c: c.update(desc="Errata"), c2=lambda c: c.update(desc="Errata"))
        env.web.version += 1
        await env.updates.run()

    monkeypatch.setattr(env.updates, "_plan", plan)
    run(go())
    view = _view(env.service)
    assert len(plans) == 2 and view[1]["desc"] == "Mine" and view[2]["desc"] == "Errata"
    assert _normal(view) == _normal(_reloaded(env.service))


def _confirming(env, records, calls):
    real = env.web.__call__

    async def web(url, params, headers):
        if "yugipedia.com" not in url:
            return await real(url, params, headers)
        calls.append(params["query"])
        return ok({"query": {"results": {name: {"printouts": {"Password": [f"{number:08d}"], "English name": [name],
                                                              "Card type": ["Monster Card"], "ATK string": [atk]}}
                                         for number, name, atk in records}}})

    env.updates.client.transport = web


def test_names_and_stats_change_once_yugipedia_agrees(env):
    calls, cards = [], _changed(c1=lambda c: c.update(atk=100), c2=lambda c: c.update(name="Renamed", atk=9))
    _confirming(env, [(2, "Renamed", "9")], calls)
    env.go(cards)
    view = _view(env.service)
    assert (view[2]["name"], view[2]["atk"]) == ("Renamed", 9) and not view[1].get("atk")
    assert len(calls) == 1 and "00000001||00000002" in calls[0]  # only the changed cards, together
    assert [(i["card_id"], i["field"], i["reason"]) for i in env.store.review()["items"]] == [(1, "atk", catalog_auto.UNCONFIRMED)]
    _confirming(env, [(1, "First Dragon", "100")], calls)  # it agrees some days later; the source has no news
    env.go(cards)
    assert _view(env.service)[1]["atk"] == 100 and env.store.review()["items"] == []


def test_without_yugipedia_a_changed_name_waits(env):
    env.go(_changed(c2=lambda c: c.update(name="Renamed")))  # the invented web knows no Yugipedia
    assert _view(env.service)[2]["name"] == "Second Mage"
    env.go(_changed(c2=lambda c: c.update(name="Renamed")))
    assert [i["field"] for i in env.store.review()["items"]] == ["name"]  # still open after the next run


def test_a_rarity_that_is_none_does_not_hold_up_the_real_one(env):
    """Old downloads hold "New" or "2" as rarity. The real one takes its place."""
    base = json.loads(open(env.service._get_db_file("en"), encoding="utf-8").read())
    base[0]["card_sets"].append({"variant_id": "old", "set_name": "Epsilon", "set_code": "EPS-EN001", "set_rarity": "New",
                                 "card_image_id": 1})
    env.service._save_json_file(env.service._get_db_file("en"), base)
    env.service._cards_cache.clear()
    env.go(_changed(c1=_add("Epsilon", "EPS-EN001", "Ultra Rare")))
    assert {r for code, r in _codes(env.service, 1) if code == "EPS-EN001"} == {"Ultra Rare"} and not env.store.review()["items"]


def _pictured(env, *ids):
    pictures = [{"id": n, "image_url": "https://example.test/a.jpg", "image_url_small": "https://example.test/s.jpg"} for n in ids]
    return _changed(c1=lambda c: c.update(card_images=pictures))


def _art(env, code="ALP-EN001"):
    return {(s["set_rarity"], s["card_image_id"]) for s in _view(env.service)[1]["card_sets"] if s["set_code"] == code}


def _art_rows(env, *rows):
    """Yugipedia rows of one code: (rarities, stated number of artworks, whether it is the other artwork)."""
    cu.yugipedia_sets.printings = lambda _: [Row("ALP-EN001", "First Dragon", rarities, arts, other, "Alpha", "EN", "2002-03-08") for rarities, arts, other in rows]
    env.lists = getattr(env, "lists", 0) + 1
    cu.write_json(env.store.path("lists"), {"changed_at": str(env.lists)})


UR, SR = "Ultra Rare", "Secret Rare"


@pytest.mark.parametrize("pictures, rows, found", [
    ((1, 11), [((UR,), 2, False)], {(UR, 1), (UR, 11)}),  # as many pictures as artworks
    ((1, 11), [((UR, SR), None, False), ((SR,), None, True)], {(UR, 1), (SR, 1), (SR, 11)}),  # the other artwork has one rarity
    ((1, 11), [((UR,), None, True)], {(UR, 1), (UR, 11)}),  # only the other artwork is listed; the first one stays
    ((1, 11, 12), [((UR,), None, False), ((UR,), None, True), ((UR,), None, True)], {(UR, 1), (UR, 11), (UR, 12)}),
    ((1, 11, 12), [((UR,), 2, False)], None),  # which of the two others is it?
    ((1, 11, 12), [((UR,), None, False), ((SR,), None, True), ((SR,), None, True)], None),
])
def test_a_code_with_several_artworks_gets_the_pictures_that_are_certain(env, pictures, rows, found):
    _art_rows(env, *rows)
    env.go(_pictured(env, *pictures))
    assert [i["id"] for i in _view(env.service)[1]["card_images"]] == list(pictures)  # new artworks arrive by themselves
    assert env.updates.questions() == []
    if found:
        assert _art(env) == found and _left(env) == {}
    else:
        assert {picture for _, picture in _art(env)} == {1} and "do not say which pictures" in _left(env)["ALP-EN001"]
    before = _codes(env.service, 1), _art(env)
    env.go(_pictured(env, *pictures))
    assert (_codes(env.service, 1), _art(env)) == before


def test_an_undone_or_refused_artwork_does_not_return(env):
    _art_rows(env, ((UR,), 2, False))
    env.go(_pictured(env, 1, 11))
    run(env.updates.undo(env.updates.updates()[-1]["id"]))
    env.go(_pictured(env, 1, 11))
    assert _art(env) == {(UR, 1)}


def test_the_answer_to_an_old_question_about_artworks_stays(env):
    env.store.record_decisions({catalog_auto._review_id("", "artwork", 1, "ALP-EN001", None, None, None): {"decision": "dismissed"}}, TODAY)
    _art_rows(env, ((UR,), 2, False))
    env.go(_pictured(env, 1, 11))
    assert _art(env) == {(UR, 1)}


def test_other_languages_have_the_artworks_of_the_english_cards(env, monkeypatch):
    monkeypatch.setattr(env.service, "_is_migrated", lambda _: True)
    cards = _pictured(env, 1, 11, 12)
    env.service._save_json_file(env.service._get_db_file("de"), json.loads(open(env.service._get_db_file("en"), encoding="utf-8").read()))
    env.web.cards["de"] = copy.deepcopy(cards)
    from src.core.models import ApiCardSet
    env.go(cards)
    run(env.service.apply_reviewed_update({}, [], [(1, ApiCardSet(variant_id="v" * 32, set_name="Alpha", set_code="ALP-EN001", set_rarity=UR, card_image_id=12))]))
    _art_rows(env, ((UR,), 2, False))  # not certain by itself, but the owner has said it for the English cards
    env.go(cards)
    german = next(c for c in json.loads(open(env.service._get_db_file("de"), encoding="utf-8").read()) if c["id"] == 1)
    assert {(s["set_rarity"], s["card_image_id"]) for s in german["card_sets"] if s["set_code"] == "ALP-EN001"} == {(UR, 1), (UR, 12)}


@pytest.mark.parametrize("ygo, yugipedia, shop, there, left", [
    ((UR, SR), (UR,), (UR,), {UR}, {SR}),  # two against one
    ((UR,), (UR, SR), (UR, SR), {UR, SR}, set()),  # the shop confirms what one of them has on top
    ((UR, SR), (UR,), (), {UR, SR}, set()),  # one against one: what is on top of all the other lists is added
    ((UR,), (SR,), (SR,), {SR}, {UR}), ((UR,), (SR,), (UR,), {UR}, {SR}),
    ((UR,), (SR,), (), {SR}, {UR}),  # nobody else knows it: the first source
    (("Common", UR), ("Short Print", UR), ("Common", UR), {"Short Print", UR}, set()),  # the same card: one name, not two
    ((UR, SR), (UR,), ("Glitter Rare", UR), {UR, SR}, set()),  # the shop has something nobody knows: it can confirm, not contradict
    ((UR,), (UR,), (UR, SR), {UR}, set()),  # a shop alone brings in nothing
])
def test_the_sources_vote_on_the_rarities_of_a_code(env, ygo, yugipedia, shop, there, left):
    _rows(env, ("EPS-EN001", "First Dragon", yugipedia, "2026-12-01"))
    _shop(env, *[("EPS-EN001", "First Dragon (2026)", rarity) for rarity in shop])
    env.go(_changed(c1=lambda c: [_add("Epsilon", "EPS-EN001", rarity)(c) for rarity in ygo]))
    assert {rarity for code, rarity in _codes(env.service, 1) if code == "EPS-EN001"} == there
    assert {one["rarity"] for one in env.store.left_out() if one["set_code"] == "EPS-EN001"} == left and env.updates.questions() == []


def test_a_product_with_another_name_has_no_vote(env):
    _rows(env, ("EPS-EN001", "First Dragon", (UR, SR), "2026-12-01"))
    _shop(env, ("EPS-EN001", "Second Mage", UR))
    env.go(_changed(c1=_add("Epsilon", "EPS-EN001", UR)))
    assert ("EPS-EN001", SR) in _codes(env.service, 1) and "shop" not in env.store.lookup("EPS-EN001")


def test_a_new_product_list_is_looked_at_without_a_new_card_database(env):
    _rows(env, ("EPS-EN001", "First Dragon", (SR,), "2026-12-01"))
    _in_file(env, 1, ("EPS-EN001", UR))
    env.go(cards := _changed(c1=_add("Epsilon", "EPS-EN001", UR)))
    assert ("EPS-EN001", SR) not in _codes(env.service, 1)
    _shop(env, ("EPS-EN001", "First Dragon", SR))
    assert run(env.updates.run())["changed"] == 1 and cards and ("EPS-EN001", SR) in _codes(env.service, 1)
    assert run(env.updates.run())["languages"] == {}


def test_a_card_that_a_list_calls_otherwise_is_found_by_its_code(env):
    """Only if the list has the name we know nowhere else, and a code with a text that is no rarity proves nothing."""
    _rows(env, ("EPS-EN001", "First Dragoon", (UR,), "2026-12-01"), ("EPS-EN002", "Second Mages", (UR,), "2026-12-01"),
          ("EPS-EN003", "Second Mage", (UR,), "2026-12-01"), ("EPS-EN005", "First Dragon", (SR,), "2026-12-01"))
    _rows(env, ("EPS-EN001", "First Dragoon", (UR, SR), "2026-12-01"))
    env.go(_changed(c1=_add("Epsilon", "EPS-EN001", UR)))
    assert ("EPS-EN001", SR) in _codes(env.service, 1)
    index = CardIndex([{"id": 1, "name": "Buzz", "card_sets": [{"set_code": "EPS-EN001", "set_rarity": "New"}]}, {"id": 2, "name": "Cut"}])
    assert index.find("EPS-EN001", "Cut") == (2, None)
    codes = catalog_auto.facts([{"id": 1, "name": "Buzz", "card_sets": [{"set_code": "EPS-EN001", "set_rarity": UR}]}],
                               [Row("EPS-EN001", "Bazz", (SR,), None, False, "E", "EN", None), Row("EPS-EN002", "Buzz", (SR,), None, False, "E", "EN", None)], TODAY)
    assert codes.get("EPS-EN001")["problems"]


def test_one_question_for_all_languages(env, monkeypatch):
    monkeypatch.setattr(env.service, "_is_migrated", lambda _: True)
    cards = _changed(c2=_add("Epsilon", "EPS-EN002", "Common"))
    env.web.cards["de"] = copy.deepcopy(UPSTREAM)
    env.service._save_json_file(env.service._get_db_file("de"), json.loads(open(env.service._get_db_file("en"), encoding="utf-8").read()))
    env.web.cards["de"] = copy.deepcopy(cards)
    env.go(cards)
    _asked(env, (2, "UND-EN001"), languages=("en", "de"))
    question, = env.updates.questions()
    assert question["languages"] == ["en", "de"] and len(env.store.review()["items"]) == 2
    assert env.service._cards_cache.keys() == {"en"}  # languages nobody looks at are not kept in memory
    env.store.decide([question["id"]], "dismissed", TODAY)
    env.go(cards)
    assert env.updates.questions() == []


def test_a_language_that_must_wait_does_not_stop_the_others(env, monkeypatch):
    for language in ("de", "fr"):
        env.web.cards[language] = _changed(c1=_add("Epsilon", "EPS-EN001", "Secret Rare"))
        env.service._save_json_file(env.service._get_db_file(language), _base(env.service))
    monkeypatch.setattr(env.service, "_is_migrated", lambda language: language != "de")
    with pytest.raises(UpdateRefused, match="de"):
        env.go()
    assert len(json.loads(open(env.service._get_db_file("fr"), encoding="utf-8").read())[0]["card_sets"]) == 3
    assert "de" not in json.loads(open(env.store.path("state"), encoding="utf-8").read())["versions"]


def test_a_damaged_list_of_decisions_stops_the_update(env):
    path = env.store.path("review")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write('{"broken')
    before = _base(env.service)
    with pytest.raises(OSError):
        env.go(_changed(c1=_add("Epsilon", "EPS-EN001", "Secret Rare")))
    assert _base(env.service) == before and open(path, encoding="utf-8").read() == '{"broken'


def _in_file(env, card_id, *printings):
    """Printings that an older version of the app has left in the card database."""
    path = env.service._get_db_file("en")
    with open(path, encoding="utf-8") as handle:
        cards = json.load(handle)
    card = next(c for c in cards if c["id"] == card_id)
    card["card_sets"] += [{"set_name": "Gamma", "set_code": code, "set_rarity": rarity, "variant_id": f"{code} {rarity}"}
                          for code, rarity in printings]
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(cards, handle)
    env.service._cards_cache.clear()


def test_a_text_that_is_no_rarity_gives_way_to_the_real_one(env):
    """The real rarity comes from the other source. Without one the text stays, and it is a doubt."""
    _in_file(env, 1, ("GAM-EN050", "New"), ("GAM-EN051", "2"))
    _rows(env, ("GAM-EN050", "First Dragon", ["Ultra Rare"], "2003-01-01"))
    env.go()
    codes = {(code, rarity) for code, rarity in _codes(env.service, 1) if code.startswith("GAM")}
    assert codes == {("GAM-EN050", "Ultra Rare"), ("GAM-EN051", "2")}
    assert [q for q in env.updates.questions() if q.get("set_code") in ("GAM-EN050", "GAM-EN051")] == []
    doubts = env.store.doubts()
    assert set(doubts) == {"GAM-EN051"} and (doubts["GAM-EN051"]["kind"], doubts["GAM-EN051"]["rarities"]) == ("no_rarity", [])


def test_a_regional_code_is_completed_where_its_list_proves_it(env):
    """An old catalog has one rarity for a German code. Yugipedia's German list has two for 050 and knows nothing of
    052; for 053 it shows that the one rarity is all there is. 054 is not in the catalog and does not come in."""
    _in_file(env, 1, *[(f"GAM-DE05{n}", "Super Rare") for n in (0, 2, 3)],
             *[(f"GAM-EN05{n}", rarity) for n in (0, 2, 3) for rarity in ("Super Rare", "Secret Rare")])
    _rows(env, *[(f"GAM-EN05{n}", "First Dragon", ["Super Rare", "Secret Rare"], "2003-01-01") for n in (0, 2, 3)],
          ("GAM-DE050", "First Dragon", ["Super Rare", "Secret Rare"], "2003-01-01"),
          ("GAM-DE053", "First Dragon", ["Super Rare"], "2003-01-01"),
          ("GAM-DE054", "First Dragon", ["Super Rare"], "2003-01-01"))
    env.go()
    german = {(code, rarity) for code, rarity in _codes(env.service, 1) if "-DE" in code}
    assert german == {("GAM-DE050", "Super Rare"), ("GAM-DE050", "Secret Rare"), ("GAM-DE052", "Super Rare"), ("GAM-DE053", "Super Rare")}
    doubts = env.store.doubts()
    assert set(doubts) == {"GAM-DE052"}
    assert (doubts["GAM-DE052"]["missing"], doubts["GAM-DE052"]["compared_with"]) == (["Secret Rare"], "GAM-EN052")


# the list of updates, undo and unusual downloads --------------------------------


def _three(env):
    return [env.go(_changed(**{f"c{n}": _add("Epsilon", f"EPS-EN00{n}", "Common") for n in range(1, last + 1)}))["languages"]["en"]["update_id"]
            for last in (1, 2, 3)]


@pytest.mark.parametrize("fault", ["unreadable", "damaged"])
def test_the_list_of_updates_is_never_written_over_after_a_read_error(env, monkeypatch, fault):
    ids, path = _three(env), env.store.path("updates")
    base = open(env.service._get_db_file("en"), "rb").read()
    good = open(path, "rb").read()
    if fault == "damaged":
        with open(path, "wb") as handle:
            handle.write(good[:-20])
    else:
        real = open

        def broken(name, *args, **kwargs):
            if str(name) == path:
                raise OSError(24, "Too many open files")
            return real(name, *args, **kwargs)

        monkeypatch.setattr("builtins.open", broken)
    with pytest.raises(Unreadable):
        env.go(_changed(c1=_add("Epsilon", "EPS-EN009", "Common")))
    if fault == "unreadable":
        monkeypatch.setattr("builtins.open", real)
        assert [u["id"] for u in env.updates.updates()] == ids
    assert open(env.service._get_db_file("en"), "rb").read() == base
    assert fault == "unreadable" or list(env.tmp.glob("catalog/updates.json.damaged-*"))


@pytest.mark.parametrize("crash", [False, True])
def test_an_update_is_listed_only_if_the_card_database_was_written(env, monkeypatch, crash):
    ids = _three(env)
    cards = _changed(**{f"c{n}": _add("Epsilon", f"EPS-EN00{n}", "Common") for n in (1, 2, 3)})
    cards[0]["desc"] = "Errata"
    real, settle = env.service._save_json_file, env.updates._settle

    def full(path, document):
        if "card_db" in path:
            raise OSError(28, "No space left on device")
        return real(path, document)

    with monkeypatch.context() as patch:
        patch.setattr(env.service, "_save_json_file", full)
        if crash:  # nothing after the failed write ran
            patch.setattr(env.updates, "_settle", lambda: None)
        for _ in range(3):
            with pytest.raises(OSError):
                env.go(cards)
            if crash:
                assert any("begun" in u for u in env.updates._list())
                settle()
    assert env.service._save_json_file == real
    assert [u["id"] for u in env.updates.updates()] == ids and len(list(env.tmp.glob("catalog/updates/*.gz"))) == 3
    env.go(cards)
    assert _view(env.service)[1]["desc"] == "Errata" and len(env.updates.updates()) == 4


def test_a_crash_after_the_card_database_was_written_keeps_the_way_back(env, monkeypatch):
    before = _base(env.service)
    settle = env.updates._settle
    monkeypatch.setattr(env.updates, "_settle", lambda: None)
    env.go(_changed(c1=_add("Epsilon", "EPS-EN001", "Secret Rare")))
    assert env.updates.updates() == []
    monkeypatch.setattr(env.updates, "_settle", settle)
    run(env.updates.undo(env.updates.updates()[0]["id"]))
    assert _base(env.service) == before


def test_undo_leaves_pictures_that_a_printing_uses(env):
    cards = _changed(c1=lambda c: c["card_images"].extend([dict(c["card_images"][0], id=77), dict(c["card_images"][0], id=78)]))
    update_id = env.go(cards)["languages"]["en"]["update_id"]
    run(env.service.add_card_variant(1, "Gamma", "GAM-EN077", "Common", image_id=77))
    done = run(env.updates.undo(update_id))
    assert [(k["card_id"], k["image_id"], k["reason"]) for k in done["kept"]] == [(1, 77, "in use")]
    env.go(cards)
    pictures = [i["id"] for i in _reloaded(env.service)[1]["card_images"]]
    assert 77 in pictures and 78 not in pictures  # and the other one stays undone


def test_what_an_undo_left_can_be_undone_later(env):
    first = env.go(_changed(c1=_add("Epsilon", "EPS-EN001", "Common")))["languages"]["en"]["update_id"]
    both = lambda c: (_add("Epsilon", "EPS-EN001", "Common")(c), _add("Epsilon", "EPS-EN002", "Common")(c))  # noqa: E731
    second = env.go(_changed(c1=both))["languages"]["en"]["update_id"]
    done = run(env.updates.undo(first))
    assert done["reverted"] == 0 and done["kept"][0]["reason"] == "changed since"
    assert not env.updates.updates()[0].get("undone") and env.store.review()["decided"] == {}
    run(env.updates.undo(second))
    assert run(env.updates.undo(first))["reverted"] == 1 and "EPS-EN001" not in {c for c, _ in _codes(env.service, 1)}
    with pytest.raises(UpdateRefused):
        run(env.updates.undo(first))


def test_undo_takes_back_every_language_of_the_run(env):
    env.web.cards["de"] = copy.deepcopy(UPSTREAM)
    run(env.service.fetch_card_database("de"))
    env.go()
    before = {lang: open(env.service._get_db_file(lang), "rb").read() for lang in ("en", "de")}
    env.web.cards["de"] = _changed(c1=_add("Epsilon", "EPS-EN001", "Secret Rare"))
    done = env.go(_changed(c1=_add("Epsilon", "EPS-EN001", "Secret Rare")))["languages"]
    assert done["en"]["update_id"] != done["de"]["update_id"]
    assert run(env.updates.undo(done["de"]["update_id"]))["languages"] == ["en", "de"]
    assert [json.loads(open(env.service._get_db_file(lang), "rb").read()) for lang in before] == [json.loads(b) for b in before.values()]


def _many(count=1500):
    cards = [_card(1000 + n, f"Knight {n}", [("Gamma", f"GAM-EN{n:04}", "Common")]) for n in range(count)]
    return copy.deepcopy(UPSTREAM) + cards


def test_far_more_changes_than_usual_are_one_question(env):
    env.go(_many())
    base = _base(env.service)
    garbage = _many()
    for card in garbage:
        card["desc"] = "AAAA"
    env.go(garbage)
    questions = env.updates.questions()
    assert _base(env.service) == base and [q["kind"] for q in questions] == ["many_changes"]
    question = questions[0]
    assert question["field"] == "cards" and question["current"] == question["proposed"] == len(garbage) and len(question["examples"]) == 5
    assert question["examples"][0]["field"] == "desc" and question["examples"][0]["proposed"] == "AAAA" != question["examples"][0]["current"]
    env.store.decide([questions[0]["id"]], "dismissed", TODAY)
    env.go(garbage)  # the same again on another day: another question
    questions = env.updates.questions()
    assert _base(env.service) == base and len(questions) == 1
    assert run(env.updates.accept([questions[0]["id"]]))["run_again"]
    env.go(garbage)
    assert _view(env.service)[1000]["desc"] == "AAAA" and env.updates.questions() == []


def test_new_sets_and_a_few_errata_are_usual(env):
    env.go(_many())
    cards = _many()
    for card in cards:
        card["card_sets"].append({"set_name": "Delta", "set_code": card["card_sets"][0]["set_code"].replace("GAM", "DEL"),
                                  "set_rarity": "Common", "set_price": "1"})
    for card in cards[:25]:
        card["desc"] = "Errata"
    env.go(cards + [_card(9000 + n, f"New {n}", [("Delta", f"DEL-EN9{n:03}", "Common")]) for n in range(300)])
    assert env.updates.questions() == [] and _view(env.service)[1001]["desc"] == "Errata" and 9299 in _view(env.service)


def test_a_new_number_for_the_same_card_is_a_question_and_never_a_second_card(env):
    env.go(copy.deepcopy(UPSTREAM) + [_card(500, "Early Knight", [("Gamma", "GAM-EN050", "Common")])])
    renamed = _card(12345678, "Early Knight", [("Gamma", "GAM-EN050", "Common"), ("Delta", "DEL-EN050", "Rare")])
    env.go(copy.deepcopy(UPSTREAM) + [renamed])
    question = env.updates.questions()[0]
    assert (question["kind"], question["current"], question["proposed"]) == ("renumbered", 500, 12345678)
    assert question["reason"] == "YGOPRODeck now has this card as 12345678, with the same name and set code (GAM-EN050)"
    assert 12345678 not in _view(env.service)
    run(env.updates.accept([question["id"]]))
    env.go(copy.deepcopy(UPSTREAM) + [renamed])
    assert 12345678 not in _view(env.service) and ("DEL-EN050", "Rare") in _codes(env.service, 500) and env.updates.questions() == []


def test_two_cards_with_one_name_can_both_be_there(env):
    env.go(copy.deepcopy(UPSTREAM) + [_card(500, "Early Knight", [("Gamma", "GAM-EN050", "Common")])])
    cards = copy.deepcopy(UPSTREAM) + [_card(501, "Early Knight", [("Gamma", "GAM-EN050", "Common"), ("Delta", "DEL-EN050", "Rare")])]
    env.go(cards)
    env.store.decide([env.updates.questions()[0]["id"]], "dismissed", TODAY)
    env.go(cards)
    assert {500, 501} <= set(_view(env.service))


def _marks(env, card_id=1):
    return {s["set_code"]: s.get("one_source") for s in _reloaded(env.service)[card_id]["card_sets"]}


def test_a_printing_from_one_source_says_so_until_the_other_agrees(env):
    name = UPSTREAM[0]["name"]
    _rows(env, ("GAM-EN041", name, ["Rare"], "2003-01-01"), ("GAM-EN042", name, ["Rare"], "2003-01-01"), ("GAM-EN043", name, ["Rare"], "2003-01-01"))
    env.go()
    assert [_marks(env)[f"GAM-EN04{n}"] for n in (1, 2, 3)] == ["yugipedia"] * 3
    _rows(env, ("GAM-EN041", name, ["Rare"], "2003-01-01"), ("GAM-EN042", name, ["Rare"], "2003-01-01"), ("GAM-EN044", name, ["Rare"], "2003-01-01"))
    env.go(_changed(c1=lambda c: (_add("Gamma", "GAM-EN041", "Rare")(c), _add("Gamma", "GAM-EN042", "Common")(c))))
    marks = _marks(env)
    assert marks["GAM-EN041"] is None and marks["GAM-EN042"] == marks["GAM-EN043"] == "yugipedia"  # nothing is taken away
    assert env.updates.questions() == []
    _shop(env, ("GAM-EN042", name, "Rare"))
    env.go()
    assert _marks(env)["GAM-EN042"] is None


def test_missing_lists_are_no_reason_to_doubt(env):
    _rows(env, ("GAM-EN041", UPSTREAM[0]["name"], ["Rare"], "2003-01-01"))
    env.go()
    _rows(env)
    env.go()
    assert env.updates.questions() == []


def test_a_regional_rarity_without_an_english_one_needs_the_whole_list(env):
    name = UPSTREAM[0]["name"]
    _in_file(env, 1, ("GAM-EN060", "Rare"), ("GAM-DE060", "Rare"))
    rows = [("GAM-EN060", name, ["Rare"], "2003-01-01"), ("GAM-DE060", name, ["Rare", "Ghost Rare"], "2003-01-01")]
    _rows(env, *rows, ("GAM-EN061", UPSTREAM[1]["name"], ["Rare"], "2003-01-01"))
    env.go()
    assert ("GAM-DE060", "Ghost Rare") not in _codes(env.service, 1) and "not complete" in _left(env)["GAM-DE060"]
    _rows(env, *rows, ("GAM-EN061", UPSTREAM[1]["name"], ["Rare"], "2003-01-01"), ("GAM-DE061", UPSTREAM[1]["name"], ["Rare"], "2003-01-01"))
    env.go()
    assert ("GAM-DE060", "Ghost Rare") in _codes(env.service, 1)


# one test per guard: each is the last thing between a fault elsewhere and the owner's data ----------------------


@pytest.mark.parametrize("fault", ["card", "order", "printing", "rarity"])
def test_guard_a_plan_that_changes_what_is_there_is_refused(env, monkeypatch, fault):
    original = catalog_auto.plan

    def wrong(inputs):
        plan = original(inputs)
        cards = [json.loads(json.dumps(c)) for c in plan.base]
        if fault == "card":
            cards.pop()
        elif fault == "order":
            cards.reverse()
        elif fault == "printing":
            cards[0]["card_sets"].pop(0)
        else:
            cards[0]["card_sets"][0]["set_rarity"] = "Ghost Rare"
        plan.base = Packed(cards)
        return plan

    monkeypatch.setattr(catalog_auto, "plan", wrong)
    monkeypatch.setattr(cu.catalog_base, "check_view", lambda *a, **k: None)  # the other guard
    base = _base(env.service)
    with pytest.raises(UpdateRefused, match="the update would"):
        env.go(_changed(c2=lambda c: c.update(desc="Errata")))
    assert _base(env.service) == base


def test_guard_an_undo_that_would_lose_something_is_refused(env, monkeypatch):
    update_id = env.go(_changed(c1=_add("Epsilon", "EPS-EN001", "Common")))["languages"]["en"]["update_id"]
    base, real = _base(env.service), env.service._view_of

    def wrong(cards, doc, *args):
        view, stats = real(cards, doc, *args)
        if not any(s.set_code == "EPS-EN001" for card in view for s in card.card_sets):  # the state after the undo
            view[1].card_sets.pop(0)
        return view, stats

    monkeypatch.setattr(env.service, "_view_of", wrong)
    with pytest.raises(cu.catalog_base.CatalogGuardError):
        run(env.updates.undo(update_id))
    assert _base(env.service) == base


def test_guard_a_new_card_whose_printing_is_owned_stays(env):
    update_id = env.go(copy.deepcopy(UPSTREAM) + [_card(9, "Ninth", [("Epsilon", "EPS-EN009", "Common")])])["languages"]["en"]["update_id"]
    env.owned.printings.ids.add(_view(env.service)[9]["card_sets"][0]["variant_id"])  # known by its printing only
    assert run(env.updates.undo(update_id))["kept"][0]["card_id"] == 9 and 9 in _reloaded(env.service)


def test_guard_two_printings_never_share_an_id(env, monkeypatch):
    taken = _view(env.service)[1]["card_sets"][0]["variant_id"]
    monkeypatch.setattr(catalog_auto, "generate_variant_id", lambda *_: taken)
    env.go(_changed(c1=_add("Epsilon", "EPS-EN001", "Common")))
    assert _left(env)["EPS-EN001"] == "its id is taken by another printing"
    assert "EPS-EN001" not in {c for c, _ in _codes(env.service, 1)}


def test_letters_that_are_no_region_are_on_the_english_lists(env):
    assert [region_of(c) for c in ("IOC-SE1", "TAMA-IN051", "SDY-A024", "SDY-G006", "LOB-I003", "LOB-DE001", "GAM-ENSE1")] == [
        "EN", "EN", "EN", "DE", "IT", "DE", "EN"]
    env.go(_changed(c1=lambda c: (_add("Gamma", "GAM-SE1", "Ultra Rare")(c), _add("Gamma", "GAM-IN051", "Ultra Rare")(c))))
    assert {("GAM-SE1", "Ultra Rare"), ("GAM-IN051", "Ultra Rare")} <= _codes(env.service, 1)


def test_what_was_not_proposed_is_listed_with_its_reason(env):
    run(env.service.update_card_fields(1, {"desc": "Mine"}))
    env.go(_changed(c1=lambda c: c.update(desc="From the source")) + [_card(9, "Ninth Knight", [("Undated", "UND-EN009", "Common")])])
    assert 9 not in {c["id"] for c in _base(env.service)} and _reasons(env.store) == {}
    found = {one["why"]: one for one in env.store.left_out()}
    assert (found["own_change"]["field"], found["own_change"]["current"], found["own_change"]["proposed"]) == ("desc", "Mine", "From the source")
    assert (found["not_confirmed"]["card_id"], found["not_confirmed"]["reason"]) == (9, "release date unknown") and len(found) == 2
    run(env.service.forget_card_edits(1))
    env.go(_changed(c1=lambda c: c.update(desc="From the source")) + [_card(9, "Ninth Knight", [("Epsilon", "EPS-EN009", "Common"), ("Undated", "UND-EN009", "Common")])])
    assert 9 in {c["id"] for c in _base(env.service)} and [one["why"] for one in env.store.left_out()] == ["not_confirmed"]
    env.go(_changed(c1=lambda c: c.update(desc="From the source")) + [_card(9, "Ninth Knight", [("Epsilon", "EPS-EN009", "Common"), ("Undated", "UND-EN009", "Common")])])
    assert _left(env) == {"UND-EN009": "release date unknown"} and _reasons(env.store) == {}  # it stays on the list


def test_what_is_left_out_has_its_english_name_if_there_is_one(env):
    for language, name in (("de", "Ritter"), ("en", "Knight"), ("fr", "Chevalier")):
        env.store.save_left_out(language, [{"card_id": 3, "name": name, "set_code": "EPS-EN003", "set_name": "E", "rarity": "New"}])
    env.store.save_left_out("de", [{"card_id": n, "name": "Ritter", "set_code": "EPS-EN003", "set_name": "E", "rarity": "New"} for n in (3, 4)])
    assert {one["card_id"]: one["name"] for one in env.store.left_out()} == {3: "Knight", 4: "Ritter"}


def _own_file(env, kind):
    """Own texts for two cards, then the file lacks one or cannot be read, as after a restart. Returns its bytes and the copy's."""
    service, db = env.service, env.tmp / "db"
    run(service.update_card_fields(1, {"desc": "Mine 1"}))
    run(service.update_card_fields(2, {"desc": "Mine 2"}))
    path = db / "overlay.json"
    if kind == "lost":
        doc = json.loads(path.read_text())
        doc["languages"]["en"]["cards"].pop("2")
        path.write_text(json.dumps(doc))
    else:
        path.write_text("{cut")
    service.overlay._kept = None
    service._cards_cache.clear()
    run(service.load_card_database("en"))
    return path.read_bytes(), (db / "overlay.last-good.json").read_bytes()


@pytest.mark.parametrize("kind", ["lost", "broken"])
def test_updates_go_on_with_the_good_copy_while_the_own_changes_are_damaged(env, kind):
    """V2-05: an update only reads the own changes; nobody has to do anything for it."""
    before = _own_file(env, kind)
    env.go(_changed(c1=lambda c: c.update(desc="New text 1"), c3=lambda c: c.update(desc="New text 3")))
    now = _reloaded(env.service)
    assert (now[1]["desc"], now[2]["desc"], now[3]["desc"]) == ("Mine 1", "Mine 2", "New text 3")
    db = env.tmp / "db"
    assert ((db / "overlay.json").read_bytes(), (db / "overlay.last-good.json").read_bytes()) == before
    with pytest.raises(catalog_overlay.OverlayDamaged):  # whatever writes that file still waits for the answer
        run(env.service.update_card_fields(3, {"desc": "Mine 3"}))
    run(env.service.use_good_overlay())
    after = _reloaded(env.service)
    assert (after[1]["desc"], after[2]["desc"], after[3]["desc"]) == ("Mine 1", "Mine 2", "New text 3")


def test_the_examples_of_an_unusual_download_say_what_is_there_now_and_after():
    was = _card(7, "Knight", [("Gamma", "GAM-EN001", "Common"), ("Gamma", "GAM-EN002", "Rare")])

    def of(**more):
        return cu._difference(was, {**was, **more})

    assert of() is None and cu._difference(was, None) == {"field": "id", "current": 7, "proposed": None}
    assert of(atk=1) == {"field": "atk", "current": was.get("atk"), "proposed": 1}
    first, second = was["card_sets"]
    assert of(card_sets=[first]) == {"field": "card_sets", "current": "GAM-EN002, Rare", "proposed": None}
    assert of(card_sets=[first, {**second, "set_rarity": "Ultra Rare"}])["proposed"] == "GAM-EN002, Ultra Rare"
