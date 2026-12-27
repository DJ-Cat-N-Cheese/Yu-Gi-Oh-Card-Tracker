"""What the deck pages say about a deck: rules, counting, owning and prices."""

import json
import os
import unicodedata
from types import SimpleNamespace

import pytest

from src.core.audit import AuditLog
from src.core.models import (ApiCard, ApiCardImage, ApiCardSet, Collection, CollectionCard, CollectionEntry,
                             CollectionVariant, Deck)
from src.services import banlist_service, deck_rules, deck_summary, updates
from src.services.shown_price import ShownPrices
from tests.api_coverage_helpers import client, env, history  # noqa: F401


def card(card_id, name, type="Effect Monster", *, race="Dragon", archetype=None, level=4, link=None, alt=(), variants=("v",), desc=""):
    images = [ApiCardImage(id=image, image_url="u", image_url_small="s") for image in (card_id, *alt)]
    sets = [ApiCardSet(variant_id=f"{variant}{card_id}", set_name="Set", set_code=f"SET-EN{card_id:03}", set_rarity="Common")
            for variant in variants]
    return ApiCard(id=card_id, name=name, type=type, frameType="x", desc=desc, race=race, archetype=archetype,
                   level=level, linkval=link, card_images=images, card_sets=sets)


CARDS = [
    card(1, "Blue-Eyes White Dragon", "Normal Monster", archetype="Blue-Eyes", level=8, alt=(1001, 1002), variants=("a", "b")),
    card(2, "Trade-In", "Spell Card", race="Normal", level=None),
    card(3, "Infinite Impermanence", "Trap Card", race="Normal", level=None,
         desc="Negate the effects of 1 monster your opponent controls. You can activate this card from your hand."),
    card(4, "Blue-Eyes Spirit Dragon", "Synchro Effect Monster", archetype="Blue-Eyes", level=9),
    card(5, "Decode Talker", "Link Monster", race="Cyberse", archetype="Code Talker", level=None, link=3),
    card(6, "Utopia", "XYZ Monster", race="Warrior", level=4),
    card(7, "Filler", "Effect Monster", race="Fiend", level=1),
    card(8, "Swinger", "Pendulum Effect Monster", race="Fiend", level=1),
]
CATALOG = deck_summary.catalog_of(CARDS)
FULL = [1, 1, 1001] + [2] * 3 + [3] * 3 + [7] * 31  # 40 cards


class Pricing:
    """``{(card, variant): price}``; a variant of ``None`` is the price of the card."""

    def __init__(self, prices):
        self.prices = prices

    def market_price_info(self, card_id, variant):
        if (card_id, variant) in self.prices:
            return {"price": self.prices[card_id, variant]}
        if (card_id, None) in self.prices:
            return {"price": self.prices[card_id, None], "card_level": True}
        return None


def limits(**cards):
    return deck_rules.BanList("TCG_2026-10-19", "TCG", "limits", "2026-10-19",
                              limits={int(name[1:]): value for name, value in cards.items()})


def points(maximum, **cards):
    return deck_rules.BanList("Genesys_2026-12-01", "Genesys", "points", "2026-12-01", max_points=maximum,
                              points={int(name[1:]): value for name, value in cards.items()})


def legality(deck, ban_list=None):
    return deck_rules.check(deck, ban_list, CATALOG.cards, CATALOG.alt_art)


def codes(result):
    return {(problem.code, problem.card_id) for problem in result.problems}


# --------------------------------------------------------------------------- rules


def legal_deck(**sections):
    """39 different cards the rules know, and one more."""
    cards = {**CATALOG.cards, **{100 + n: card(100 + n, f"Card {n}") for n in range(40)}}
    deck = Deck(main=[100 + n for n in range(40)], **sections)
    return deck, cards


def test_three_states():
    deck, cards = legal_deck()
    assert deck_rules.check(deck, None, cards, {}).state == "not_checked"
    assert deck_rules.check(deck, limits(), cards, {}).state == "legal"
    assert deck_rules.check(deck, limits(_100=0), cards, {}).state == "not_legal"


def test_a_deck_with_a_card_nobody_knows_is_never_called_legal():
    deck, cards = legal_deck()
    deck.side = [999999]
    result = deck_rules.check(deck, limits(), cards, {})
    assert result.state == "not_checked" and codes(result) == {("unknown_card", 999999)}
    deck.main[0] = 1
    assert deck_rules.check(deck, limits(_1=0), cards, {}).state == "not_legal"


def test_alternate_artworks_share_the_limit_in_every_section():
    deck = Deck(main=[1, 1001], side=[1002])
    assert ("too_many", 1) in codes(legality(deck, limits(_1=2)))
    assert ("too_many", 1) in codes(legality(deck, limits(_1002=2)))  # the list may name the artwork
    assert ("too_many", 1) not in codes(legality(deck, limits()))
    assert ("too_many", 1) in codes(legality(Deck(main=[1, 1001, 1002], side=[1])))  # three copies, list or not


def test_points_count_alternate_artworks_and_links_are_not_allowed():
    result = legality(Deck(main=[1, 1001, 2], side=[2]), points(100, _1=30, _2=10))
    assert result.points == 80 and ("too_many_points", None) not in codes(result)
    assert ("too_many_points", None) in codes(legality(Deck(main=[1, 1001], side=[1002, 2]), points(99, _1=30, _2=10)))
    result = legality(Deck(main=[8], extra=[5, 6]), points(100))
    assert {("not_in_format", 5), ("not_in_format", 8)} <= codes(result) and ("not_in_format", 6) not in codes(result)


def test_wrong_sections_and_sizes_without_a_list():
    result = legality(Deck(main=[4], extra=[1001, *[6] * 15], side=[4, 1]))
    assert {("wrong_section", 4), ("wrong_section", 1)} <= codes(result)  # the Side Deck takes everything
    assert {problem.section for problem in result.problems if problem.code == "too_many_cards"} == {"extra"}
    assert {problem.section for problem in result.problems if problem.code == "too_few_cards"} == {"main"}
    assert result.state == "not_checked"


# --------------------------------------------------------------------------- lists on disk


@pytest.fixture
def lists(tmp_path, monkeypatch):
    folder = tmp_path / "banlists"
    folder.mkdir()
    monkeypatch.setattr(banlist_service, "BANLIST_DIR", str(folder))

    def save(name, cards, **more):
        (folder / f"{name}.json").write_text(json.dumps({"name": name, "type": "classical", "cards": cards, **more}))

    save("TCG_2026-07-01", {"1": "Limited"})
    save("TCG_2026-10-19", {"1": "Forbidden", "2": "Semi-Limited", "3": "Unlimited"})
    save("Genesys_2026-12-01", {"1": "30", "2": "x"}, type="genesys", max_points=100)
    save("Goat, our house rules", {"1": "Banned"})
    (folder / "broken.json").write_text("{")
    (folder / "wrong.json").write_text("[]")
    return SimpleNamespace(folder=folder, save=save)


def test_lists_newest_first_and_broken_ones_left_out(lists):
    found = deck_rules.BanLists().all()
    assert [(entry.name, entry.newest, entry.own) for entry in found] == [
        ("Genesys_2026-12-01", True, False), ("Goat, our house rules", True, True),
        ("TCG_2026-10-19", True, False), ("TCG_2026-07-01", False, False)]
    assert dict(found[2].limits) == {1: 0, 2: 2, 3: 3} and dict(found[0].points) == {1: 30}
    assert deck_rules.find("TCG", found).name == "TCG_2026-10-19"
    assert deck_rules.find("TCG_2026-07-01", found).name == "TCG_2026-07-01"
    assert deck_rules.find("OCG", found) is None


@pytest.mark.parametrize("content, reason", [
    ({"cards": {"1": "verboten", "2": "Limited"}}, "1 of 2 entries"),
    ({"cards": {"1": 0}}, "not understood"),
    ({"cards": {"x": "Limited"}}, "not understood"),
    ({"name": "x"}, "no cards"),
    ({"cards": ["1"]}, "no cards"),
    ({"type": "genesys", "max_points": 100, "cards": {"1": "33.5"}}, "not understood"),
    ({"type": "genesys", "max_points": 100, "cards": {"1": "-5"}}, "not understood"),
    ({"type": "genesys", "max_points": None, "cards": {"1": "5"}}, "how many points"),
])
def test_a_list_that_is_not_understood_allows_nothing(lists, content, reason):
    (lists.folder / "Odd.json").write_text(json.dumps(content))
    odd = deck_rules.find("Odd", deck_rules.BanLists().all())
    deck, cards = legal_deck()
    result = deck_rules.check(deck, odd, cards, {})
    assert result.state == "not_checked" and reason in result.reason
    deck.main[:4] = [100] * 4  # what is understood still counts
    assert deck_rules.check(deck, odd, cards, {}).state == "not_legal"


def test_limits_are_understood_in_other_spellings():
    assert [deck_rules.limit_of(text) for text in ("Semi Limited", "semi-limited", "LIMITED", "Banned", "Unlimited", "")] == [
        2, 2, 1, 0, 3, None]


def test_allowed_is_said_only_for_what_was_checked():
    deck, cards = legal_deck(extra=[5])
    goat = deck_rules.BanList("Goat_2005-04-01", "Goat", "limits", "2005-04-01", limits={1: 1})
    result = deck_rules.check(deck, goat, cards, {})
    assert result.state == "within_limits" and "Goat" in result.reason
    house = deck_rules.BanList("Goat, our rules", "Goat, our rules", "limits", own=True, limits={1: 1})
    assert deck_rules.check(deck, house, cards, {}).state == "legal"
    cards[105] = cards[105].model_copy(update={"card_sets": []})
    result = deck_rules.check(deck, limits(_1=1), cards, {})
    assert result.state == "within_limits" and cards[105].name in result.reason


def test_an_own_list_never_passes_for_the_official_one(lists):
    lists.save("TCG", {"1": "Unlimited"})
    found = deck_rules.BanLists().all()
    assert deck_rules.find("TCG", found).name == "TCG_2026-10-19"


def test_a_changed_list_is_read_again(lists):
    reader = deck_rules.BanLists()
    assert reader.all()
    lists.save("Goat, our house rules", {"1": "Limited", "2": "Limited"})
    assert next(entry for entry in reader.all() if entry.own).cards == 2


# --------------------------------------------------------------------------- summary


def summarize(deck, **options):
    return deck_summary.summarize(deck, CATALOG, **options)


def test_counts_archetypes_and_curve():
    result = summarize(Deck(main=FULL, extra=[4, 4, 5, 6], side=[1, 999]))
    assert result["counts"] == {"main": 40, "extra": 4, "side": 2, "monsters": 34, "spells": 3, "traps": 3, "unknown": 1}
    # both artworks are one card; the Side Deck does not make an archetype
    assert result["archetypes"][0] == {"name": "Blue-Eyes", "cards": 2, "main": 3, "extra": 2, "copies": 5}
    assert result["main_archetype"] == "Blue-Eyes"
    assert result["curve"] == [
        {"kind": "level", "value": 1, "main": 31, "extra": 0}, {"kind": "level", "value": 8, "main": 3, "extra": 0},
        {"kind": "level", "value": 9, "main": 0, "extra": 2}, {"kind": "rank", "value": 4, "main": 0, "extra": 1},
        {"kind": "link", "value": 3, "main": 0, "extra": 1}]
    assert result["hand_traps"]["copies"] == 3 and result["hand_traps"]["cards"][0]["card_id"] == 3
    assert result["opening_hand"]["hand_trap"] == pytest.approx(0.3376, abs=1e-3)
    assert result["owned"] is result["missing_cost"] is None and result["missing"] == []


def test_key_cards_keep_the_artwork_of_the_deck():
    deck = Deck(main=[1001, 1, 2, 2, 2, 7], extra=[4, 4, 6])
    names = [(entry["card_id"], entry["image_id"], entry["copies"]) for entry in summarize(deck)["key_cards"]]
    assert names == [(4, 4, 2), (1, 1001, 2), (6, 6, 1), (2, 2, 3), (7, 7, 1)]
    first = summarize(deck, cover=1002)["key_cards"][0]
    assert (first["card_id"], first["image_id"]) == (1, 1002)
    not_in_deck = summarize(deck, cover=3)["key_cards"][0]
    assert not_in_deck["card_id"] == 3 and not_in_deck["copies"] == 0


def test_owned_and_missing_with_prices():
    prices = deck_summary.Prices(ShownPrices(Pricing({(1, "a1"): 12.5, (1, "b1"): 3.999, (2, None): "0.10", (4, "v4"): "nan"})), CATALOG)
    deck = Deck(main=[1, 1001, 2, 2], extra=[4], side=[1])
    result = summarize(deck, owned_map={1: 1, 2: 5}, prices=prices, with_cards=True)
    assert result["owned"] == {"needed": 6, "owned": 3, "missing": 3, "share": 0.5}
    assert {entry["card_id"]: entry["quantity"] for entry in result["missing"]} == {1: 2, 4: 1}
    assert result["missing_cost"] == {"amount": "8.00", "currency": "EUR", "unpriced": 1, "general": False}  # the cheaper printing, twice
    assert result["value"]["general"]  # card 2 has only a price of the card: "from"
    lines = {entry["card_id"]: entry for entry in result["cards"]}
    assert lines[2]["owned"] == 5 and lines[2]["missing"] == 0
    assert lines[2]["price"] == {"amount": "0.10", "currency": "EUR", "exact": False, "state": "card"}
    assert lines[4]["price"] is None and lines[1]["main"] == 2 and lines[1]["side"] == 1


def test_an_unknown_price_is_unknown_and_nothing_missing_costs_nothing():
    prices = deck_summary.Prices(ShownPrices(Pricing({})), CATALOG)
    assert summarize(Deck(main=[1]), owned_map={}, prices=prices)["missing_cost"]["amount"] is None
    assert summarize(Deck(main=[1]), owned_map={1: 1}, prices=prices)["missing_cost"] == {
        "amount": "0.00", "currency": "EUR", "unpriced": 0, "general": False}


@pytest.mark.parametrize("deck, text", [
    (Deck(), ""),
    (Deck(main=[7] * 6 + [1], extra=[6], side=[1]), "Mostly Fiend monsters, 6 of 7."),
    (Deck(main=[2, 2, 7]), ""),  # what stands beside it anyway is not said again
    (Deck(main=[7, 1, 3], extra=[5, 5, 5, 6, 6]), "3 of 5 Extra Deck cards are Link monsters."),
])
def test_the_automatic_text_only_counts(deck, text):
    assert summarize(deck)["automatic_text"] == text


def test_an_empty_deck_has_no_chances_and_no_share():
    result = summarize(Deck(), owned_map={}, with_cards=True)
    assert result["opening_hand"]["monster"] is None and result["owned"]["share"] is None and result["cards"] == []


# --------------------------------------------------------------------------- routes


@pytest.fixture
def decks(client, env, lists, monkeypatch):
    monkeypatch.setattr(deck_rules, "ban_lists", deck_rules.BanLists())
    monkeypatch.setattr(updates, "shown_prices", ShownPrices(Pricing({(1, None): 2})))
    stack = CollectionEntry(quantity=1, storage_location="Binder", storage_position="P1-S1")
    collection = Collection(name="Mine", cards=[CollectionCard(card_id=1, name="Blue-Eyes White Dragon", variants=[
        CollectionVariant(variant_id="v", set_code="LOB-001", rarity="Ultra Rare", entries=[stack])])])
    env.pm.save_collection(collection, "mine.json")
    for name, folder, main in (("Dragons", "main", [1, 1001, 2]), ("Magic", "Casual", [2, 2])):
        assert client.post("/api/v1/decks", json={"name": name, "folder": folder, "main": main}).status_code == 201
    return client


def test_all_collections_are_counted_together(decks, env):
    stack = CollectionEntry(quantity=2)
    env.pm.save_collection(Collection(name="More", cards=[CollectionCard(card_id=2, name="Trade", variants=[
        CollectionVariant(variant_id="w", set_code="LOB-002", rarity="Common", entries=[stack])])]), "more.json")

    def owned(collection):
        return decks.get("/api/v1/decks/Dragons/summary", params={"collection": collection}).json()["owned"]["owned"]

    listed = {deck["filename"][:-4]: deck["summary"]["owned"]["missing"] for deck in decks.get("/api/v1/decks", params={"summary": True, "collection": "*"}).json()}
    assert (owned("mine.json"), owned("more.json"), owned("*")) == (1, 1, 2) and listed == {"Dragons": 1, "Magic": 0}


def test_the_list_with_and_without_summary(decks):
    plain = decks.get("/api/v1/decks").json()
    assert all("summary" not in deck for deck in plain)
    listed = decks.get("/api/v1/decks", params={"summary": True, "collection": "mine.json", "banlist": "TCG", "sort": "name"}).json()
    dragons = listed[0]["summary"]
    assert listed[0]["owned_count"] == dragons["owned"]["owned"] == 1  # both ways count alike
    assert dragons["missing_cost"] == {"amount": "2.00", "currency": "EUR", "unpriced": 1, "general": False}
    assert dragons["legality"]["banlist"] == "TCG_2026-10-19" and dragons["legality"]["state"] == "not_legal"
    assert dragons["cards"] is None and dragons["card_ids"] == [1, 2]


@pytest.mark.parametrize("path, content, state", [
    ("latin.ydk", "#created by J\xfcrgen\n#main\n1\n".encode("latin-1"), [1]),
    ("bom.ydk", b"\xef\xbb\xbf#extra\n4\n", [4]),
    ("square.ydk", "#main\n1\n\u00b2\n".encode(), [1]),
    ("big.ydk", b"#main\n1\n" + b"9" * 5000 + b"\n", [1]),
    ("dots..ydk", b"#main\n1\n", [1]),
    ("Blue\u2026.ydk", b"#main\n1\n", [1]),
    ("Folder&More/x.ydk", b"#main\n1\n", [1]),
    ("\U0001F525/x.ydk", b"#main\n1\n", [1]),
    ("utf16.ydk", "#main\n1\n".encode("utf-16"), None),
])
def test_one_odd_file_never_costs_the_list(decks, env, path, content, state):
    file = env.tmp / "decks" / path
    file.parent.mkdir(exist_ok=True)
    file.write_bytes(content)
    folder, _, name = path.rpartition("/")
    for query in ({}, {"summary": True}):
        listed = {deck["key"]: deck for deck in decks.get("/api/v1/decks", params=query).json()}
        assert set(listed) == {"main/Dragons.ydk", "Casual/Magic.ydk", f"{folder or 'main'}/{name}"}
    odd = listed[f"{folder or 'main'}/{name}"]
    opened = decks.get(f"/api/v1/decks/{name}", params={"folder": folder or "main"})
    if state is None:
        assert odd["summary"] is None and "UTF-16" in odd["unreadable"] and opened.status_code == 400
    else:
        assert odd["summary"]["card_ids"] == state and odd["unreadable"] is None and opened.status_code == 200


def test_missing_details_are_explained(decks, env):
    assert decks.get("/api/v1/decks/tree").json()[0]["problem"] is None
    (env.tmp / "decks" / ".deck_library.json").write_text("{")
    decks.get("/api/v1/decks")
    assert "damaged" in decks.get("/api/v1/decks/tree").json()[0]["problem"]


def test_a_ban_list_that_is_gone_never_costs_the_list(decks):
    listed = decks.get("/api/v1/decks", params={"summary": True, "banlist": "OCG"}).json()
    assert [deck["summary"]["legality"]["unavailable"] for deck in listed] == ["OCG", "OCG"]


def test_the_list_of_the_deck_wins_and_follows_its_family(decks, lists):
    def used(**query):
        by_name = {deck["display_name"]: deck["summary"]["legality"]
                   for deck in decks.get("/api/v1/decks", params={"summary": True, **query}).json()}
        return by_name["Dragons"]["banlist"], by_name["Magic"]["banlist"]

    def choose(value):
        answer = decks.patch("/api/v1/decks/Dragons/metadata", json={"banlist": value})
        assert answer.status_code == 200 and answer.json()["banlist"] == value

    assert used() == (None, None)
    choose("TCG")
    assert used(banlist="Genesys") == ("TCG_2026-10-19", "Genesys_2026-12-01")
    lists.save("TCG_2027-01-01", {})
    assert used()[0] == "TCG_2027-01-01"
    choose("")
    assert used(banlist="Genesys")[0] is None
    choose(None)
    assert used(banlist="Genesys")[0] == "Genesys_2026-12-01"
    assert decks.patch("/api/v1/decks/Dragons/metadata", json={"banlist": "Nope"}).status_code == 404
    choose("Goat, our house rules")
    (lists.folder / "Goat, our house rules.json").unlink()
    gone = decks.get("/api/v1/decks/Dragons/summary").json()["legality"]
    assert gone["state"] == "not_checked" and gone["unavailable"] == "Goat, our house rules"


def test_the_summary_of_a_deck_saved_and_unsaved(decks):
    query = {"collection": "mine.json", "banlist": "Genesys"}
    saved = decks.get("/api/v1/decks/Dragons/summary", params=query).json()
    assert saved["legality"]["genesys"] == {"points": 60, "limit": 100} and saved["cards"][0]["points"] == 30
    assert saved["value"] == {"amount": "4.00", "currency": "EUR", "unpriced": 1, "general": False}
    before = len(history())
    unsaved = decks.post("/api/v1/decks/summary", json={"main": [1, 1001, 2], **query}).json()
    assert unsaved == saved and len(history()) == before
    gone = decks.get("/api/v1/decks/Dragons/summary", params={"banlist": "Nope"}).json()["legality"]
    assert (gone["state"], gone["unavailable"]) == ("not_checked", "Nope")
    assert decks.get("/api/v1/decks/Nope/summary").status_code == 404
    assert decks.get("/api/v1/decks/Dragons/summary", params={"collection": "../x.json"}).status_code == 400
    in_other_storage = decks.get("/api/v1/decks/Dragons/summary", params={**query, "storage": "Box"}).json()
    assert in_other_storage["owned"]["owned"] == 0


def test_the_pull_list_says_where_the_copies_are(decks):
    result = decks.get("/api/v1/decks/Dragons/pull-list", params={"collection": "mine.json"}).json()
    assert result["groups"][0]["storage_location"] == "Binder"
    assert result["groups"][0]["entries"][0]["storage_position"] == "P1-S1"
    assert {entry["card_id"]: entry["missing"] for entry in result["missing_cards"]} == {1: 1, 2: 1}
    assert decks.get("/api/v1/decks/Dragons/pull-list", params={"collection": "none.json"}).status_code == 404


def test_details_are_one_entry_in_the_history(decks):
    before = len(history("deck", "main/Dragons.ydk"))
    answer = decks.patch("/api/v1/decks/Dragons/metadata", json={
        "favorite": True, "tags": ["A", "a"], "notes": "Mine", "format_label": " Edison ", "cover_card_id": 1001})
    assert answer.json()["format_label"] == "Edison" and answer.json()["chosen_cover_id"] == 1001
    assert answer.json()["tags"] == ["A"] and len(history("deck", "main/Dragons.ydk")) == before + 1
    answer = decks.patch("/api/v1/decks/Dragons/metadata", json={"notes": None, "cover_card_id": None})
    assert answer.json()["notes"] == "Mine" and answer.json()["chosen_cover_id"] is None


def test_a_preview_saves_nothing_and_both_decks_can_be_kept(decks):
    body = {"ydk": "#main\n2\n999\n", "name": "Dragons"}
    before = len(history())
    preview = decks.post("/api/v1/decks/import", params={"preview": True}, json=body)
    assert preview.status_code == 200 and len(history()) == before
    found = preview.json()
    assert (found["exists"], found["free_name"], found["total"], found["known"]) == (True, "Dragons (2)", 2, 1)
    assert found["unknown_card_ids"] == [999] and found["main"] == [2, 999]
    assert decks.post("/api/v1/decks/import", json=body).status_code == 409
    kept = decks.post("/api/v1/decks/import", json={**body, "keep_both": True})
    assert kept.status_code == 201 and kept.json()["filename"] == "Dragons (2).ydk"
    assert decks.get("/api/v1/decks/Dragons").json()["main"] == [1, 1001, 2]


@pytest.mark.parametrize("card_id", [-5, 0, 2**31 + 1, 10**30])
def test_a_number_that_is_no_card_id_is_refused(decks, card_id):
    assert decks.post("/api/v1/decks", json={"name": "New", "main": [card_id]}).status_code == 422
    assert decks.put("/api/v1/decks/Dragons", json={"side": [card_id]}).status_code == 422
    assert decks.get("/api/v1/decks/Dragons").json()["main"] == [1, 1001, 2]


def test_names_that_no_disk_can_store_are_refused(decks):
    for name in ("\u30d6" * 120, "\U0001F525" * 70):
        assert decks.post("/api/v1/decks", json={"name": name[:120], "main": [1]}).status_code == 400
    assert decks.post("/api/v1/decks", content=b'{"name": "\\ud800", "main": [1]}').status_code in (400, 422)
    assert decks.post("/api/v1/deck-folders", json={"path": "y" * 300}).status_code == 400
    assert decks.post("/api/v1/deck-folders", json={"path": "\u30d6" * 85}).status_code == 201


def test_a_long_name_leaves_room_for_the_number(decks):
    name = "\u30d6" * 66
    body = {"ydk": "#main\n1\n", "name": "\u30d6" * 120, "keep_both": True}
    assert [decks.post("/api/v1/decks/import", json=body).json()["name"] for _ in range(2)] == [name, f"{name} (2)"]
    longest = "\u30d6" * 83
    assert decks.post("/api/v1/decks", json={"name": longest, "main": [1]}).status_code == 201
    assert decks.post(f"/api/v1/decks/{longest}/duplicate", json={}).json()["name"].endswith(" (Copy)")


@pytest.mark.parametrize("title, name", [
    ("A: B/C", "A BC"), ("Wait\u2026 what", "Wait what"), ("100%2F", "100 2F"), ("100% Burn", "100% Burn"),
    ("...", "Imported Deck"), ("v1..v2", "v1.v2"), ("a\nb", "a b"), (" .x", "x"), ("\uff0e\uff0e/etc", "etc"),
    ("Pok\u00e9mon \U0001F525", "Pok\u00e9mon \U0001F525"),
])
def test_any_title_can_be_imported(decks, title, name):
    answer = decks.post("/api/v1/decks/import", json={"ydk": "#main\n1\n", "name": title})
    assert answer.status_code == 201 and answer.json()["name"] == name


def test_several_decks_at_once(decks):
    both = [{"filename": "Dragons"}, {"folder": "Casual", "filename": "Magic.ydk"}, {"filename": "Dragons.ydk"}]
    moved = decks.post("/api/v1/decks/bulk-move", json={"decks": both, "destination_folder": "Casual"}).json()
    assert moved["done"] == [{"folder": "Casual", "filename": "Dragons.ydk"}]
    assert [error["filename"] for error in moved["errors"]] == ["Magic.ydk"]  # it is there already
    now = [{"folder": "Casual", "filename": "Dragons"}, {"folder": "Casual", "filename": "Magic"}, {"filename": "Gone"}]
    deleted = decks.post("/api/v1/decks/bulk-delete", json={"decks": now}).json()
    assert len(deleted["done"]) == 2 and deleted["errors"][0]["error"] == "Deck not found"
    entries = [entry for entry in history("deck") if entry["action"] == "delete"]
    assert len({entry["correlation_id"] for entry in entries}) == 1 and entries[0]["before"]["main"]
    assert decks.post("/api/v1/decks/bulk-delete", json={"decks": [{"filename": "../x"}]}).status_code == 400


def test_a_deleted_deck_comes_back_whole(decks, env):
    details = {"tags": ["Control"], "notes": "Side in against Spells", "favorite": True, "cover_card_id": 2, "banlist": ""}
    assert decks.patch("/api/v1/decks/Magic/metadata", params={"folder": "Casual"}, json=details).status_code == 200
    before = decks.get("/api/v1/decks/Magic", params={"folder": "Casual"}).json()
    path = os.path.join(env.pm.decks_dir, "Casual", "Magic.ydk")
    undo = decks.delete("/api/v1/decks/Magic", params={"folder": "Casual"}).json()["undo"]
    assert decks.get("/api/v1/decks/Magic", params={"folder": "Casual"}).status_code == 404
    assert decks.post("/api/v1/decks/restore", json={"undo": undo}).json() == {
        "done": [{"folder": "Casual", "filename": "Magic.ydk"}], "errors": [], "undo": [], "undo_id": None}
    after = decks.get("/api/v1/decks/Magic", params={"folder": "Casual"}).json()
    assert after == before
    # and byte for byte, with comments, line ends and notes the history hides
    content = b"#created by me\r\n# my comment \xc3\xa9\r\n#main\r\n2\r\n!side\r\n"
    with open(path, "wb") as f:
        f.write(content)
    notes = "Bearer abcdef oyk_abc_def"
    decks.patch("/api/v1/decks/Magic/metadata", params={"folder": "Casual"}, json={"notes": notes})
    undo = decks.delete("/api/v1/decks/Magic", params={"folder": "Casual"}).json()["undo"]
    assert "oyk_abc" not in str(history("deck"))
    decks.post("/api/v1/decks/restore", json={"undo": undo})
    with open(path, "rb") as f:
        assert f.read() == content
    assert decks.get("/api/v1/decks/Magic", params={"folder": "Casual"}).json()["metadata"]["notes"] == notes


@pytest.mark.parametrize("mode", ["move_to_main", "delete_contents"])
def test_a_folder_with_other_files_stays_and_says_so(decks, env, mode):
    folder = os.path.join(env.pm.decks_dir, "Casual")
    os.makedirs(os.path.join(folder, "Empty"))
    for name in ("my scan.jpg", ".DS_Store"):
        with open(os.path.join(folder, name), "wb") as f:
            f.write(b"picture")
    answer = decks.delete("/api/v1/deck-folders", params={"path": "Casual", "mode": mode}).json()
    assert answer["folder_stays"] is True and answer["left"] == ["my scan.jpg"]
    assert sorted(os.listdir(folder)) == [".DS_Store", "my scan.jpg"]
    assert ("Magic.ydk" in env.pm.list_decks("main")) is (mode == "move_to_main")
    if mode == "delete_contents":
        assert decks.post("/api/v1/decks/restore", json={"undo": answer["undo"]}).json()["done"] == [
            {"folder": "Casual", "filename": "Magic.ydk"}]
    os.remove(os.path.join(folder, "my scan.jpg"))
    answer = decks.delete("/api/v1/deck-folders", params={"path": "Casual", "mode": mode}).json()
    assert answer["folder_stays"] is False and answer["left"] == [] and not os.path.exists(folder)


def full_disk(monkeypatch, env, *endings):
    write = env.pm._atomic_write_text

    def full(path, *args, **kwargs):
        if path.endswith(endings) or ".deleted" in endings and ".deleted" in path:
            raise OSError(28, "No space left on device")
        return write(path, *args, **kwargs)
    monkeypatch.setattr(env.pm, "_atomic_write_text", full)


def test_a_deck_is_not_deleted_without_a_copy(decks, env, monkeypatch):
    full_disk(monkeypatch, env, ".deleted")
    refused = decks.delete("/api/v1/decks/Dragons")
    assert refused.status_code == 503 and "No space left" in refused.json()["detail"]
    both = {"decks": [{"filename": "Dragons"}, {"folder": "Casual", "filename": "Magic"}]}
    answer = decks.post("/api/v1/decks/bulk-delete", json=both).json()
    assert answer["done"] == answer["undo"] == [] and len(answer["errors"]) == 2
    folder = decks.delete("/api/v1/deck-folders", params={"path": "Casual", "mode": "delete_contents"}).json()
    assert folder["folder_stays"] is True and folder["left"] == ["Magic.ydk"] and folder["undo"] == []
    assert env.pm.list_decks("main") == ["Dragons.ydk"] and env.pm.list_decks("Casual") == ["Magic.ydk"]


def test_undo_does_not_need_the_history(decks, env, monkeypatch):
    def fail(*_, **__):
        raise OSError(13, "Permission denied")
    monkeypatch.setattr(AuditLog, "_append_line", fail)  # the class: audit is one log per account (multi-user)
    undo = decks.delete("/api/v1/decks/Dragons").json()["undo"]
    assert len(undo) == 1 and env.pm.list_decks("main") == []
    assert decks.post("/api/v1/decks/restore", json={"undo": undo}).json()["errors"] == []
    assert decks.get("/api/v1/decks/Dragons").json()["main"] == [1, 1001, 2]


def test_undo_can_be_repeated_after_a_full_disk(decks, env, monkeypatch):
    decks.patch("/api/v1/decks/Dragons/metadata", json={"notes": "Mine"})
    undo = decks.delete("/api/v1/decks/Dragons").json()["undo"]
    with monkeypatch.context() as patch:
        full_disk(patch, env, ".deck_library.json")
        answer = decks.post("/api/v1/decks/restore", json={"undo": undo}).json()
        assert answer["done"] == [] and "No space left" in answer["errors"][0]["error"]
        assert env.pm.list_decks("main") == []
    assert decks.post("/api/v1/decks/restore", json={"undo": undo}).json()["errors"] == []
    assert decks.get("/api/v1/decks/Dragons").json()["metadata"]["notes"] == "Mine"


def test_a_folder_deleted_with_its_decks_comes_back_with_their_details(decks, env):
    os.rename(env.tmp / "decks" / "Casual", env.tmp / "decks" / "Fun & Games")
    query = {"folder": "Fun & Games"}
    decks.patch("/api/v1/decks/Magic/metadata", params=query, json={"notes": "Mine", "favorite": True, "banlist": "TCG"})
    before = decks.get("/api/v1/decks/Magic", params=query).json()
    undo = decks.delete("/api/v1/deck-folders", params={"path": "Fun & Games", "mode": "delete_contents"}).json()["undo"]
    assert not (env.tmp / "decks" / "Fun & Games").exists()
    assert decks.post("/api/v1/decks/restore", json={"undo": undo}).json()["errors"] == []
    assert decks.get("/api/v1/decks/Magic", params=query).json() == before


def test_bringing_back_never_overwrites_and_takes_only_deleted_decks(decks):
    undo = decks.post("/api/v1/decks/bulk-delete", json={"decks": [
        {"filename": "Dragons"}, {"folder": "Casual", "filename": "Magic"}]}).json()["undo"]
    assert len(undo) == 2
    assert decks.post("/api/v1/decks", json={"name": "Dragons", "main": [2]}).status_code == 201
    result = decks.post("/api/v1/decks/restore", json={"undo": undo}).json()
    assert result["done"] == [{"folder": "Casual", "filename": "Magic.ydk"}]
    assert result["errors"][0]["filename"] == "Dragons.ydk"
    assert decks.get("/api/v1/decks/Dragons").json()["main"] == [2]
    created = next(entry["id"] for entry in history("deck") if entry["action"] == "create")
    refused = decks.post("/api/v1/decks/restore", json={"undo": [created, "nothing"]}).json()
    assert refused["done"] == [] and len(refused["errors"]) == 2


def _make(decks, name, folder="main", main=(1,), notes=""):
    assert decks.post("/api/v1/decks", json={"name": name, "folder": folder, "main": list(main)}).status_code == 201
    assert decks.patch(f"/api/v1/decks/{name}/metadata", params={"folder": folder}, json={"notes": notes}).status_code == 200


@pytest.mark.parametrize("old, new", [("Tour", "tour"), (unicodedata.normalize("NFD", "Pok\u00e9mon"), "Pok\u00e9mon")])
@pytest.mark.parametrize("made_again", [False, True])
def test_undo_finds_a_folder_that_is_spelled_differently_by_now(decks, env, old, new, made_again):
    os.makedirs(os.path.join(env.pm.decks_dir, old))
    _make(decks, "Mine", old, notes="my notes")
    if made_again:
        undo = decks.delete("/api/v1/deck-folders", params={"path": old, "mode": "delete_contents"}).json()["undo"]
        assert decks.post("/api/v1/deck-folders", json={"path": new}).status_code == 201
    else:
        undo = decks.delete("/api/v1/decks/Mine", params={"folder": old}).json()["undo"]
        os.rename(os.path.join(env.pm.decks_dir, old), os.path.join(env.pm.decks_dir, new))
    answer = decks.post("/api/v1/decks/restore", json={"undo": undo}).json()
    assert answer["errors"] == [] and answer["done"] == [{"folder": new, "filename": "Mine.ydk"}]
    listed = [deck["folder"] for deck in decks.get("/api/v1/decks").json() if deck["filename"] == "Mine.ydk"]
    assert listed == [new]
    assert decks.get("/api/v1/decks/Mine", params={"folder": new}).json()["metadata"]["notes"] == "my notes"
    assert len([name for name in os.listdir(env.pm.decks_dir) if name.lower().startswith(("tour", "pok"))]) == 1


def test_undo_of_two_decks_with_one_name_does_not_mix_them(decks):
    undo = []
    for number in (1, 2):
        _make(decks, "Twin", main=(number,), notes=f"notes {number}")
        undo += decks.delete("/api/v1/decks/Twin").json()["undo"]
    answer = decks.post("/api/v1/decks/restore", json={"undo": undo}).json()
    assert len(answer["done"]) == 1 and [error["error"] for error in answer["errors"]] == ["A deck with that name exists by now"]
    deck = decks.get("/api/v1/decks/Twin").json()
    assert (deck["main"], deck["metadata"]["notes"]) == ([1], "notes 1")


def test_a_file_that_cannot_be_read_is_not_renamed_moved_or_copied(decks, env):
    path = os.path.join(env.pm.decks_dir, "wide.ydk")
    with open(path, "wb") as f:
        f.write("#main\n1\n".encode("utf-16"))
    before = sorted(os.listdir(env.pm.decks_dir)), sorted(os.listdir(os.path.join(env.pm.decks_dir, "Casual")))
    for action, body in (("rename", {"new_name": "other"}), ("move", {"destination_folder": "Casual"}), ("duplicate", {})):
        assert decks.post(f"/api/v1/decks/wide/{action}", json=body).status_code == 400
        assert before == (sorted(os.listdir(env.pm.decks_dir)), sorted(os.listdir(os.path.join(env.pm.decks_dir, "Casual")))), action


@pytest.mark.parametrize("sign", ["\x85", "\u2028", "\x0b", "\x1e"])
def test_a_comment_never_becomes_a_card(decks, sign):
    text = f"#main\n1\n#a{sign}77\n2\r3\r\n"
    answer = decks.post("/api/v1/decks/import", json={"name": "Commented", "ydk": text})
    assert answer.status_code == 201 and answer.json()["main"] == [1, 2, 3]


def test_a_folder_names_the_decks_that_stayed(decks, env, monkeypatch):
    _make(decks, "Stuck", "Casual")
    remove = type(env.pm)._remove_deck_file

    def refuse(self, group, filename, *args):
        if filename == "Stuck.ydk":
            raise PermissionError(1, "Operation not permitted")
        return remove(self, group, filename, *args)

    monkeypatch.setattr(type(env.pm), "_remove_deck_file", refuse)
    answer = decks.delete("/api/v1/deck-folders", params={"path": "Casual", "mode": "delete_contents"}).json()
    assert answer["folder_stays"] is True and "Stuck.ydk" in answer["left"]
    assert answer["errors"] == [{"folder": "Casual", "filename": "Stuck.ydk", "error": "Operation not permitted"}]


def test_a_ban_list_is_saved_in_the_words_todays_app_knows(decks, lists):
    words = {"1": "forbidden", "2": "banned", "3": "semi limited", "4": " Limited ", "5": "UNLIMITED"}
    saved = decks.put("/api/v1/banlists/House", json={"cards": words, "type": "classical"}).json()
    assert saved["cards"] == {"1": "Forbidden", "2": "Forbidden", "3": "Semi-Limited", "4": "Limited", "5": "Unlimited"}
    points = decks.put("/api/v1/banlists/Points", json={"cards": {"1": " 30 "}, "type": "genesys"}).json()
    assert points["cards"] == {"1": "30"}


def test_a_ban_list_is_only_replaced_while_it_is_the_one_that_was_read(decks, lists):
    def put(cards, **more):
        return decks.put("/api/v1/banlists/House", json={"cards": cards, "type": "classical", **more})

    first = put({"1": "Limited"}, revision=None).json()["revision"]
    assert put({"9": "Limited"}, revision=None).status_code == 409  # another device was faster with a new one
    assert decks.get("/api/v1/banlists/House").json()["revision"] == first
    second = put({"1": "Forbidden"}, revision=first).json()["revision"]
    late = put({"9": "Limited"}, revision=first)
    assert (late.status_code, late.json()["code"]) == (409, "revision_changed")
    assert decks.get("/api/v1/banlists/House").json()["cards"] == {"1": "Forbidden"} and second != first
    assert put({"2": "Limited"}).status_code == 200  # as before, for whoever does not say what they saw


def test_ban_lists_with_details_and_a_name_with_a_comma(decks, lists):
    assert "TCG_2026-10-19" in decks.get("/api/v1/banlists").json()  # agents still get the names
    details = decks.get("/api/v1/banlists", params={"details": True}).json()
    assert {entry["name"]: entry["own"] for entry in details}["Goat, our house rules"] is True
    copy = decks.put("/api/v1/banlists/Goat, for friends", json={"cards": {"1": "Limited"}, "type": "classical"})
    assert copy.status_code == 200
    assert copy.json() == {"name": "Goat, for friends", "type": "classical", "cards": {"1": "Limited"}, "revision": copy.json()["revision"]}
    for name in ("TCG", "tcg", "Goat", "TCG_2099-01-01"):
        assert decks.put(f"/api/v1/banlists/{name}", json={"cards": {"1": "Limited"}}).status_code == 400
    assert decks.put("/api/v1/banlists/Goat", json={"cards": {"1": "Limited"}, "date": "2099-01-01"}).status_code == 400
    for body in ({"cards": {"1": "verboten"}}, {"cards": {"x": "Limited"}}, {"cards": {"1": "2.5"}, "type": "genesys"}):
        assert decks.put("/api/v1/banlists/Mine", json=body).status_code == 400
    (lists.folder / "array.json").write_text('{"cards": ["1"]}')
    assert decks.get("/api/v1/banlists/array").status_code == 409
    # the old page took any name, so a list with such a one can still be opened
    lists.save("old $ name", {"1": "Limited"})
    assert decks.get("/api/v1/banlists/old $ name").json()["cards"] == {"1": "Limited"}
    assert decks.get("/api/v1/banlists/..%2Fbroken").status_code == 404
    for name in ("..", ".hidden", "a..b", "a:b", "a|b", "ends.", "a\\b", "a$b"):
        assert decks.put(f"/api/v1/banlists/{name}", json={"cards": {}}).status_code in (400, 404, 405), name


from tests.web_helpers import server  # noqa: E402,F401


def test_scopes(server):
    visitor = server.browser(signed_in=False)
    reader, writer = server.bearer("read"), server.bearer("write")
    body = {"decks": [{"filename": "x"}]}
    assert visitor.get("/api/v1/decks", params={"summary": True}).status_code == 401
    assert visitor.post("/api/v1/decks/summary", json={}).status_code == 401
    assert visitor.post("/api/v1/decks/bulk-move", json={**body, "destination_folder": "a"}, headers=reader).status_code == 403
    assert visitor.post("/api/v1/decks/bulk-delete", json=body, headers=writer).status_code == 403
    assert visitor.post("/api/v1/decks/restore", json={"undo": ["x"]}, headers=reader).status_code == 403
    assert visitor.put("/api/v1/banlists/x", json={"cards": {}}, headers=writer).status_code == 403
    assert visitor.get("/api/v1/decks/x/pull-list", params={"collection": "a.json"}).status_code == 401
