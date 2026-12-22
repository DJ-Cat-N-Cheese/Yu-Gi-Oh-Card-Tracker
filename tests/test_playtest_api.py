"""The playtest board over HTTP: every action of the old page, what a view may see, and how long a duel lives."""

import json
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api import common, routes
from src.api.auth import Principal, get_principal
from src.api.errors import install_error_handlers
from src.core.models import ApiCard, ApiCardImage, Deck
from src.services import playtest_duels
from tests.api_coverage_helpers import env, history  # noqa: F401

BASE = "/api/v1/playtest/duels"


def card(card_id, name, type="Effect Monster", race="Dragon", alt=()):
    images = [ApiCardImage(id=image, image_url="u", image_url_small="s") for image in (card_id, *alt)]
    return ApiCard(id=card_id, name=name, type=type, frameType="x", desc="", race=race, atk=1000, card_images=images, card_sets=[])


CARDS = [card(1, "White Dragon", alt=(101,)), card(2, "Trade", "Spell Card", "Normal"), card(3, "Mirror", "Trap Card", "Normal"),
         card(4, "Meadow", "Spell Card", "Field"), card(5, "Utopia", "XYZ Monster"), card(6, "Swinger", "Pendulum Effect Monster")]
ALL_ACTIONS = {"play", "attack", "new_hand", "reset_duel", "move", "draw", "mill", "shuffle", "excavate", "mark_searched", "set_phase",
               "next_phase", "next_turn", "adjust_lp", "toggle_face_down", "toggle_battle_position", "set_position", "attach_material",
               "detach_material", "adjust_counters", "spawn_token", "remove_token", "flip_coin", "roll_die", "undo", "redo", "clear_log", "set_view"}


@pytest.fixture(autouse=True)
def table(env, monkeypatch):  # noqa: F811
    async def cards(language="en"):
        return CARDS

    monkeypatch.setattr(common.ygo_service, "load_card_database", cards)
    monkeypatch.setattr(playtest_duels.duels, "_duels", {})
    env.pm.save_deck(Deck(name="Mine", main=[1] * 10 + [101], extra=[5, 5], side=[]), "Mine.ydk")
    env.pm.save_deck(Deck(name="Theirs", main=[1, 2, 3, 4, 6] * 4, extra=[5], side=[]), "Theirs.ydk")


@pytest.fixture
def client(table):
    app = FastAPI()
    app.include_router(routes.router)
    install_error_handlers(app)
    app.dependency_overrides[get_principal] = lambda: Principal(kind="user", name="admin", scope="admin")
    with TestClient(app) as test_client:
        yield test_client


class Game:
    def __init__(self, client, **setup):
        answer = client.post(BASE, json={"you": {"filename": "Mine"}, "other": {"filename": "Theirs.ydk"}, "seed": "7"} | setup)
        assert answer.status_code == 201, answer.text
        self.client, self.now = client, answer.json()

    def do(self, action, status=200, key=None, **values):
        answer = self.client.post(f"{BASE}/{self.now['id']}/actions", json={"do": {"action": action, **values}, "key": key})
        assert answer.status_code == status, answer.text
        if status == 200:
            assert answer.json()["version"] >= self.now["version"]
            self.now = answer.json()
        return answer.json()

    def find(self, name, side="p2", place="hand"):
        return next(one["id"] for one in self.now[side][place] if one and one["name"] == name)

    def to_hand(self, name, side="p2"):
        """The card, in the hand of that side."""
        if name not in [one["name"] for one in self.now[side]["hand"]]:
            self.do("play", card=self.find(name, side, "deck"), verb="to_hand")
        return self.find(name, side)


@pytest.fixture
def game(client):
    return Game(client)


def test_a_new_duel(game):
    now = game.now
    assert (now["turn"], now["active"], now["phase"], now["view"], now["seed"]) == (1, "p1", "DP", "both", "7")
    for side, deck, extra in (("p1", 6, 2), ("p2", 15, 1)):
        assert [len(now[side][place]) for place in ("hand", "deck", "extra", "grave", "banished")] == [5, deck, extra, 0, 0]
        assert now[side]["lp"] == 8000 and now[side]["monsters"] == [None] * 5
    assert {one["card_id"] for one in now["p1"]["hand"] + now["p1"]["deck"]} == {1, 101}
    assert {one["name"] for one in now["p1"]["hand"] + now["p1"]["deck"]} == {"White Dragon"}  # the other artwork is the same card
    assert not now["can_undo"]


def test_alone_and_the_other_side_first(client):
    now = Game(client, other=None, first="p2").now
    assert now["active"] == "p2" and now["p2"]["deck_name"] is None and now["p2"]["hand"] == []


def test_the_contract_has_every_action_of_the_old_page(client):
    spec = client.app.openapi()["components"]["schemas"]
    options = [spec[one["$ref"].rsplit("/", 1)[1]] for one in spec["DuelActionRequest"]["properties"]["do"]["oneOf"]]
    names = {name for one in options for action in [one["properties"]["action"]] for name in action.get("enum", [action.get("const")])}
    assert names == ALL_ACTIONS  # "select_card" only marked a card in the page


def test_every_action(game):
    dragon, trade = game.to_hand("White Dragon"), game.to_hand("Trade")
    game.do("play", card=dragon, verb="normal_summon", zone="MMZ", slot=2, player="p2")
    assert game.now["p2"]["monsters"][2]["id"] == dragon
    game.do("attack", card=dragon)
    assert "attacks directly" in game.now["log"][0]["text"]
    game.do("toggle_battle_position", card=dragon)
    assert game.now["p2"]["monsters"][2]["defense_position"]
    game.do("set_position", card=dragon, position="ATK")
    assert not game.now["p2"]["monsters"][2]["defense_position"]
    game.do("toggle_face_down", card=dragon)
    assert game.now["p2"]["monsters"][2]["face_down"]
    game.do("toggle_face_down", card=dragon)
    game.do("adjust_counters", card=dragon, by=2, kind="Spell")
    assert game.now["p2"]["monsters"][2]["counters"] == {"Spell": 2}
    game.do("move", card=trade, zone="MAIN_DECK", bottom=True)
    assert game.now["p2"]["deck"][-1]["id"] == trade

    utopia = game.now["p1"]["extra"][0]["id"]
    game.do("play", card=utopia, verb="special_summon_atk", zone="EMZ", slot=1, player="p1")
    assert game.now["extra_zones"][1]["id"] == utopia
    material = game.now["p1"]["hand"][0]["id"]
    game.do("attach_material", card=material, to=utopia)
    assert [one["id"] for one in game.now["extra_zones"][1]["materials"]] == [material]
    game.do("detach_material", card=material)
    assert game.now["p1"]["grave"][0]["id"] == material
    game.do("attack", card=utopia, target=dragon)

    game.do("draw", player="p1", count=2)
    assert (len(game.now["p1"]["hand"]), len(game.now["p1"]["deck"])) == (6, 4)
    game.do("mill", player="p1")
    assert len(game.now["p1"]["grave"]) == 2
    game.do("mark_searched", player="p1")
    assert game.now["p1"]["searched"]
    game.do("shuffle", player="p1")
    assert not game.now["p1"]["searched"]
    game.do("new_hand", player="p1")
    assert len(game.now["p1"]["hand"]) == 5

    game.do("set_phase", phase="MP1")
    game.do("next_phase")
    assert game.now["phase"] == "BP"
    game.do("next_turn")
    assert (game.now["turn"], game.now["active"], game.now["phase"]) == (2, "p2", "DP")
    game.do("adjust_lp", player="p1", amount=-1500)
    game.do("adjust_lp", player="p1", mode="halve")
    assert game.now["p1"]["lp"] == 3250
    game.do("adjust_lp", player="p1", mode="set", amount=100)
    assert game.now["p1"]["lp"] == 100

    game.do("spawn_token", player="p1", name="Sheep", atk=5, defense=6)
    token = game.now["p1"]["monsters"][0]
    assert (token["kind"], token["card_id"], token["name"], token["atk"], token["defense"]) == ("token", None, "Sheep", 5, 6)
    game.do("remove_token", card=token["id"])
    assert game.now["p1"]["monsters"][0] is None
    game.do("flip_coin")
    game.do("roll_die")
    assert game.now["coin"] in ("HEADS", "TAILS") and 1 <= game.now["die"] <= 6

    game.do("undo")
    game.do("redo")
    game.do("clear_log")
    assert game.now["log"] == []
    game.do("reset_duel")
    assert game.now["turn"] == 1 and game.now["p1"]["lp"] == 8000
    game.do("undo")
    assert game.now["p1"]["lp"] == 100


def test_what_is_not_possible_changes_nothing(game):
    trade = game.to_hand("Trade")
    answer = game.do("play", 409, card=trade, verb="normal_summon")
    assert answer["code"] == "not_possible" and "cannot be summoned" in answer["detail"]
    assert game.do("play", 409, card="c999", verb="to_gy")["detail"] == "This card is not there any more"
    assert game.do("redo", 409)["detail"] == "There is nothing to redo"
    assert game.client.get(f"{BASE}/{game.now['id']}").json() == game.now
    for wrong in ({"action": "draw", "player": "p3"}, {"action": "draw", "player": "p1", "count": 10**9}, {"action": "explode"}, {}):
        assert game.client.post(f"{BASE}/{game.now['id']}/actions", json={"do": wrong}).status_code == 422


def test_the_same_key_draws_once(game):
    game.do("draw", player="p1", key="k1")
    game.do("draw", player="p1", key="k1")
    assert len(game.now["p1"]["hand"]) == 6
    game.do("draw", player="p1", key="k2")
    assert len(game.now["p1"]["hand"]) == 7


def test_a_view_never_gets_what_it_may_not_see(game):
    game.do("play", card=game.to_hand("Mirror"), verb="set_st")
    game.do("play", card=game.to_hand("Swinger"), verb="set_monster")
    game.do("play", card=game.now["p1"]["hand"][0]["id"], verb="set_monster")
    game.do("set_view", view="p1")
    now = game.now
    for place in ("hand", "deck", "extra"):
        assert {(one["name"], one["card_id"], one["kind"]) for one in now["p2"][place]} == {(None, None, "hidden")}
    assert now["p2"]["spells"][0]["name"] is None and now["p2"]["monsters"][0]["pendulum"] is False
    assert now["p1"]["monsters"][0]["name"] == "White Dragon"  # the own face-down card
    assert "Mirror" not in json.dumps(now) and "Swinger" not in json.dumps(now)
    game.do("play", card=now["p2"]["spells"][0]["id"], verb="flip_face_up")
    assert game.now["p2"]["spells"][0]["name"] == "Mirror"
    game.do("excavate", player="p2", count=2)
    assert [one["name"] is not None for one in game.now["p2"]["deck"][:3]] == [True, True, False]


def test_revealed_cards_until_they_leave_the_deck(game):
    game.do("excavate", player="p1", count=3)
    top = [one["id"] for one in game.now["p1"]["deck"][:3]]
    assert game.now["revealed"] == {"player": "p1", "cards": top}
    game.do("play", card=top[1], verb="to_hand")
    assert game.now["revealed"]["cards"] == [top[0], top[2]]
    game.do("shuffle", player="p1")
    assert game.now["revealed"] is None


def order(duel):
    return [one["id"] for one in duel["p2"]["hand"] + duel["p2"]["deck"]]


def test_the_seed_gives_the_same_order(client):
    first = Game(client, seed="lucky day")
    assert order(Game(client, seed="lucky day").now) == order(first.now) == order(Game(client, seed=first.now["seed"]).now)
    before = order(first.now)
    first.do("reset_duel")
    assert order(first.now) == before  # chosen, so it stays


def test_without_a_seed_every_start_is_another_and_can_be_repeated(client):
    game = Game(client, seed=None)
    seen = [order(game.now)]
    for _ in range(3):
        game.do("reset_duel")
        seen.append(order(game.now))
    assert len({tuple(one) for one in seen}) > 1
    assert order(Game(client, seed=game.now["seed"]).now) == seen[-1]
    game.do("undo")
    assert order(Game(client, seed=game.now["seed"]).now) == seen[-2]


def test_deck_files_and_history_stay_as_they_are(game, env):  # noqa: F811
    before, entries = (env.tmp / "decks" / "Mine.ydk").read_bytes(), len(history())
    game.do("draw", player="p1")
    game.do("reset_duel")
    assert (env.tmp / "decks" / "Mine.ydk").read_bytes() == before and len(history()) == entries


def test_wrong_decks(client, env):  # noqa: F811
    def start(name, folder="main"):
        return client.post(BASE, json={"you": {"filename": name, "folder": folder}})

    assert start("Missing").status_code == 404
    assert start("../Mine").status_code == 400 and start("Mine", "../decks").status_code == 400
    env.pm.save_deck(Deck(name="Huge", main=[1] * 501, extra=[], side=[]), "Huge.ydk")
    assert start("Huge").json()["code"] == "not_possible"


def test_duels_belong_to_who_started_them_and_end(client, monkeypatch):
    ids = [Game(client).now["id"] for _ in range(4)]
    assert [one["id"] for one in client.get(BASE).json()] == ids[:0:-1]  # the newest three
    assert client.get(f"{BASE}/{ids[0]}").status_code == 404
    client.app.dependency_overrides[get_principal] = lambda: Principal(kind="api_key", name="admin", scope="write", key_id="k")
    assert client.get(BASE).json() == [] and client.get(f"{BASE}/{ids[1]}").status_code == 404
    assert client.delete(f"{BASE}/{ids[1]}").status_code == 404
    client.app.dependency_overrides[get_principal] = lambda: Principal(kind="user", name="admin", scope="admin")
    assert client.delete(f"{BASE}/{ids[1]}").status_code == 204
    assert client.get(f"{BASE}/{ids[1]}").status_code == 404
    real = time.time
    monkeypatch.setattr(playtest_duels.time, "time", lambda: real() + playtest_duels.KEEP_SECONDS + 1)
    assert client.get(BASE).json() == []
