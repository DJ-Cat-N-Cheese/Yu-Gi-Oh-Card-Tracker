"""What the web app loads once: catalog, prices, vocabulary, compact collection, last choices."""

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

from src.api import common, routes_app
from src.core import persistence as persistence_module
from src.core.models import (ApiCard, Collection, CollectionCard, CollectionEntry, CollectionVariant,
                             StorageDefinition)
from src.core.persistence import PersistenceManager
from src.core.utils import LANGUAGE_COUNTRY_MAP, normalize_set_code
from src.services import app_data, catalog_sets, ygo_api
from src.services.price_rule import cents as cents_of
from src.services.pricing_service import PricingService
from src.services.market_values import CardRef
from src.services.shown_price import ShownPrices
from tests.web_helpers import WEB, server  # noqa: F401

SET_LIST = [{"code": "AAA", "name": "Alpha Set", "date": "2024-05-01"}, {"code": "BBB", "name": "Beta", "date": None}]


def _card(card_id, name, **fields):
    images = [{"id": image, "image_url": "", "image_url_small": ""} for image in fields.pop("images", [card_id])]
    return ApiCard(**{"id": card_id, "name": name, "type": "Effect Monster", "frameType": "effect",
                      "desc": f"Text of {name}", "card_images": images, **fields})


def _printing(code, rarity, name="Alpha Set", variant="", image=None):
    return {"set_name": name, "set_code": code, "set_rarity": rarity, "variant_id": variant or f"{code}{rarity}",
            "card_image_id": image}


@pytest.fixture
def cards():
    return [
        _card(1, "Test Dragon", type="Synchro Tuner Monster", typeline=["Dragon", "Synchro", "Tuner", "Effect"],
              race="Dragon", attribute="DARK", archetype="Test", level=0, atk=-1, **{"def": 0}, images=[1, 11],
              card_sets=[_printing("AAA-EN001", "Ultra Rare"), _printing("AAA-EN001", "Rare", image=11),
                         _printing("AAA-SE1", "Rare", name="Alpha Set: Special Edition")]),
        _card(2, "Test Trap", type="Trap Card", race="Counter", attribute="",
              card_sets=[_printing("BBB-DE002", "Common", name="Beta")]),
        _card(3, "Test Token", type="Token", linkval=2, linkmarkers=["Top", "Bottom-Left"]),
    ]


class FakeCatalog:
    def __init__(self, cards, folder):
        self.cards, self.folder, self.set_list, self.asked, self.times_shown = cards, folder, SET_LIST, [], {}

    async def load_card_database(self, language="en"):
        self.asked.append(language)
        return self.cards if language == "en" else [_card(1, "Testdrache", desc="Deutscher Text")]

    async def get_all_sets_info(self):
        if isinstance(self.set_list, Exception):
            raise self.set_list
        return self.set_list

    def _get_db_file(self, language="en"):
        return str(self.folder / f"cards_{language}.json")


@pytest.fixture
def app(server, tmp_path, monkeypatch, cards):  # noqa: F811
    monkeypatch.setattr(ygo_api, "DB_DIR", str(tmp_path / "db"))
    monkeypatch.setattr(ygo_api, "SETS_FILE", str(tmp_path / "db" / "sets.json"))
    monkeypatch.setattr(persistence_module, "DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(common, "persistence", PersistenceManager(data_dir=str(tmp_path / "data" / "collections")))
    for language in ("en", "de"):
        (tmp_path / f"cards_{language}.json").write_text("[]")
    server.catalog = FakeCatalog(cards, tmp_path)
    server.pricing = PricingService(str(tmp_path / "prices" / "daily.json"), str(tmp_path / "prices" / "offers.json"))
    server.pricing.daily_pricing = {"1": {"AAA-EN001Ultra Rare": {"cardmarket": {"2026-01-01": 9, "2026-01-02": 12.345}}}}
    server.data = app_data.AppData(server.catalog, ShownPrices(server.pricing))
    monkeypatch.setattr(routes_app, "data", server.data)
    server.client = server.browser()
    return server


def _get(app, address, status=200, **headers):
    answer = app.client.get("/api/v1" + address, headers=headers)
    assert answer.status_code == status, answer.text
    return answer


def _catalog(app, part):
    return _get(app, f"/app/catalog/{_get(app, '/app/manifest').json()['catalog']['version']}/{part}")


def test_manifest_names_the_versions_and_languages(app):
    manifest = _get(app, "/app/manifest")
    assert manifest.headers["cache-control"] == "no-store"
    body = manifest.json()
    assert body["catalog"] | {"version": ""} == {"version": "", "cards": 3, "printings": 4, "languages": ["en", "de"]}
    assert body["server_id"] == app_data.SERVER_ID
    assert body["vocabulary"] == _get(app, "/app/vocabulary").json()["version"]


def test_cards_are_columns_of_equal_length_and_zero_stays_a_value(app):
    answer = _catalog(app, "cards")
    assert "immutable" in answer.headers["cache-control"] and "private" in answer.headers["cache-control"]
    body = answer.json()
    assert body["id"] == [1, 2, 3]
    assert {len(value) for name, value in body.items() if name in ("name", "type", "level", "attack", "images")} == {3}
    assert (body["level"][0], body["attack"][0], body["defense"][0]) == (0, -1, 0)  # 0 is a value, -1 a question mark
    assert (body["level"][1], body["attack"][1], body["attribute"][1]) == (None, None, None)
    assert body["images"][0] == [1, 11]  # every artwork
    assert body["category_sets"][body["categories"][0]] == ["Effect", "Synchro", "Tuner"]
    assert [body["kinds"][number] for number in body["type"]] == ["monster", "trap", "token"]


def test_printings_name_exact_sets_and_their_day(app):
    body = _catalog(app, "printings").json()
    assert body["card"] == [0, 0, 0, 1]
    assert body["code"] == ["AAA-EN001", "AAA-EN001", "AAA-SE1", "BBB-DE002"]
    assert body["image"] == [None, 11, None, None]
    assert body["sets"] == [
        {"code": "AAA", "name": "Alpha Set", "released": "2024-05-01", "code_released": "2024-05-01", "picture": None, "cover": "AAA", "source_name": None},
        # Shares the code with another set, so its own day is not known.
        {"code": "AAA", "name": "Alpha Set: Special Edition", "released": None, "code_released": "2024-05-01", "picture": None, "cover": "AAA", "source_name": None},
        {"code": "BBB", "name": "Beta", "released": None, "code_released": None, "picture": None, "cover": "BBB", "source_name": None}]


def test_a_set_whose_name_has_html_signs_in_one_place_only_is_the_same_set():
    card = ApiCard(id=1, name="A", type="Normal Monster", frameType="normal", desc="", card_sets=[
        {"set_name": name, "set_code": "DEC-EN001", "set_rarity": "Rare", "set_price": "0"} for name in ("Alpha&apos;s Decks", "Alpha's Decks")])
    for listed in ("Alpha&apos;s Decks", "Alpha's Decks"):
        found = app_data.printing_columns([card], [{"id": "DEC~alphas", "code": "DEC", "name": listed, "date": "2020-01-01", "primary": True, "picture": "own.jpg"}])
        assert [(one["cover"], one["released"], one["picture"]) for one in found["sets"]] == [("DEC", "2020-01-01", "own.jpg")] * 2
        assert catalog_sets.SetMatcher([{"id": "DEC~big", "code": "DEC", "name": "Big", "primary": True},
                                        {"id": "DEC~alphas", "code": "DEC", "name": listed, "primary": False}]).set_id("DEC-EN001", "Alpha&apos;s Decks") == "DEC~alphas"


def test_texts_come_in_the_order_of_the_cards_and_are_never_downloaded(app):
    assert _catalog(app, "texts").json()["text"][0] == "Text of Test Dragon"
    german = _catalog(app, "texts?language=de")
    assert german.json()["name"] == ["Testdrache", None, None]
    assert "immutable" not in german.headers["cache-control"]
    version = _get(app, "/app/manifest").json()["catalog"]["version"]
    missing = _get(app, f"/app/catalog/{version}/texts?language=fr", 404).json()
    assert (missing["code"], missing["field"]) == ("language_missing", "language")
    assert "fr" not in app.catalog.asked


def test_a_changed_catalog_has_a_new_version_and_the_old_address_ends(app, cards):
    old = _get(app, "/app/manifest").json()
    app.catalog.cards = [cards[0], cards[1]]
    new = _get(app, "/app/manifest").json()
    assert new["catalog"]["version"] != old["catalog"]["version"] and new["prices"]["version"] != old["prices"]["version"]
    for address in (f"/app/catalog/{old['catalog']['version']}/cards", f"/app/prices/{old['prices']['version']}"):
        assert _get(app, address, 404).json()["code"] == "version_changed"


def test_link_arrows_are_sent_as_the_catalog_names_them(app):
    body = _catalog(app, "cards").json()
    assert body["arrows"] == [None, None, 0] and body["arrow_sets"] == [["Top", "Bottom-Left"]]


def test_a_corrected_card_text_changes_the_version(app, cards):
    old = _get(app, "/app/manifest").json()["catalog"]["version"]
    app.catalog.cards = [cards[0].model_copy(update={"desc": "Corrected"}), *cards[1:]]
    assert _get(app, "/app/manifest").json()["catalog"]["version"] != old


def test_the_same_catalog_keeps_its_version_after_a_restart(app):
    old = _get(app, "/app/manifest").json()["catalog"]["version"]
    routes_app.data = app_data.AppData(app.catalog, ShownPrices(app.pricing))
    assert _get(app, "/app/manifest").json()["catalog"]["version"] == old


def test_without_a_list_of_sets_only_the_days_are_missing(app, monkeypatch):
    app.catalog.set_list = OSError("offline")
    assert {entry["code_released"] for entry in _catalog(app, "printings").json()["sets"]} == {None}
    app.catalog.set_list = SET_LIST
    assert {entry["code_released"] for entry in _catalog(app, "printings").json()["sets"]} == {None}  # not asked again yet
    monkeypatch.setattr(app_data, "SET_LIST_RETRY_SECONDS", 0)
    assert "2024-05-01" in {entry["code_released"] for entry in _catalog(app, "printings").json()["sets"]}


def test_prices_are_cents_and_a_missing_price_is_never_zero(app):
    app.pricing._card_view = {"2": {"price": 0.5, "date": "2026-01-03", "source": "x", "card_level": True}}
    body = _get(app, f"/app/prices/{_get(app, '/app/manifest').json()['prices']['version']}").json()
    assert body["cents"] == [1234, None, None, 50]
    states = [body["states"][number] for number in body["state"]]
    assert states == ["normal", "none", "none", "card"]  # a price of the card alone is marked
    assert body["dates"][body["date"][0]] == "2026-01-02" and body["date"][1] is None


@pytest.mark.parametrize("price, cents", [(0, None), ("0.00", None), (None, None), ("n/a", None), (float("inf"), None),
                                          (float("nan"), None), ("12345.00", 1234500), (0.05, 5)])
def test_cents(price, cents):
    assert cents_of(price) == cents


def test_vocabulary_writes_everything_out(app):
    body = _get(app, "/app/vocabulary").json()
    rarities = {entry["id"]: entry for entry in body["rarities"]}
    assert rarities["Secret Rare"]["label"] == "Secret Rare" and rarities["Secret Rare"]["short"] == "ScR"
    assert rarities["Starlight Rare"]["short"] == "StR"
    platinum = rarities["Platinum Secret Rare"]
    assert (platinum["short"], platinum["badge"], platinum["tiny"]) == ("PS", "Platinum Secret", "PlScR")
    shorts = [entry["short"] for entry in body["rarities"]]
    assert len(shorts) == len(set(shorts))
    assert [entry["id"] for entry in body["conditions"]][:2] == ["Mint", "Near Mint"]
    assert {entry["id"] for entry in body["languages"]} == set(LANGUAGE_COUNTRY_MAP)  # every language is offered (F2)
    limited = [re.compile(pattern) for pattern in body["limited_editions"]]
    assert [any(rule.search(code) for rule in limited) for code in ("LC01-EN001", "ABPF-ENSE1", "LOB-EN001")] == [True, True, False]
    assert all(entry["label"] for name in body if name not in ("version", "regions", "limited_editions") for entry in body[name])


class FakeSearch:
    def __init__(self):
        self.calls = []

    def search(self, query, **options):
        self.calls.append((query, options))
        fields = ("name", "rarity", "set_code", "description")
        return [SimpleNamespace(card_id=number, score=900.0 - number, match_field=field, matched_text=field.title())
                for number, field in enumerate(fields)]


def test_search_leaves_codes_and_rarities_to_the_browser(app, monkeypatch):
    search = FakeSearch()
    monkeypatch.setattr(routes_app, "search_service", search)
    body = _get(app, "/app/search?q=drak%20magican&language=de").json()
    assert [(hit["card_id"], hit["field"]) for hit in body["hits"]] == [(0, "name"), (3, "description")]
    assert search.calls == [("drak magican", {"limit": 500, "primary_language": "de"})]  # no collection: no storages
    _get(app, "/app/search?q=" + "x" * 101, 422)
    _get(app, "/app/search?q=%20", 200)
    assert _get(app, "/app/search?q=x&language=fr", 404).json()["code"] == "language_missing"


def test_the_browser_strips_the_region_of_a_set_code_like_the_server(app):
    """web/src/data/setCodes.test.ts reads the same cases."""
    cases = json.loads((Path(__file__).parent.parent / "web/src/data/setCodes.cases.json").read_text())
    assert cases["regions"] == _get(app, "/app/vocabulary").json()["regions"]
    for code, stripped in cases["stripped"].items():
        assert normalize_set_code(code) == stripped


def _save(entries, name="Mine.json"):
    common.persistence.save_collection(Collection(
        name="Mine", storage_definitions=[StorageDefinition(name="Box A"), StorageDefinition(name="Empty", type="Binder")],
        cards=[CollectionCard(card_id=1, name="Test Dragon", variants=[
            CollectionVariant(variant_id="v", set_code="AAA-EN001", rarity="Rare", image_id=11, entries=entries)])]), name)


def test_compact_collection_has_one_place_per_stack(app):
    _save([CollectionEntry(quantity=120, storage_location="Box A", purchase_price=1.5, language="de"),
           CollectionEntry(condition="Played", storage_location="Old shelf", purchase_price=0)])
    body = _get(app, "/collections/Mine.json/compact").json()
    entries = body["entries"]
    assert {len(column) for column in entries.values()} == {2}
    assert entries["quantity"] == [120, 1] and entries["paid_cents"] == [150, None]
    assert [body["languages"][number] for number in entries["language"]] == ["de", "EN"]  # as stored, to name the stack
    assert [body["conditions"][number] for number in entries["condition"]] == ["Near Mint", "Played"]
    assert [body["storages"][number]["name"] for number in entries["storage"]] == ["Box A", "Old shelf"]
    assert [storage["name"] for storage in body["storages"]] == ["Box A", "Empty", "Old shelf"]
    assert body["names"] == {"1": "Test Dragon"}


def test_an_unchanged_collection_is_not_sent_again(app):
    _save([CollectionEntry()])
    first = _get(app, "/collections/Mine.json/compact")
    assert first.headers["etag"] == f'"{first.json()["revision"]}"' and len(first.json()["revision"]) == 20
    assert _get(app, "/collections/Mine.json/compact", 304, **{"If-None-Match": f'W/{first.headers["etag"]}'}).content == b""
    _save([CollectionEntry(quantity=2)])
    changed = _get(app, "/collections/Mine.json/compact", **{"If-None-Match": first.headers["etag"]})
    assert changed.json()["entries"]["quantity"] == [2]


def test_compact_refuses_other_files(app, tmp_path):
    (tmp_path / "data" / "secret.json").write_text("{}")
    for name in ("..%2Fsecret.json", "..%252Fsecret.json"):
        _get(app, f"/collections/{name}/compact", 404)
    for name in ("..%5Csecret.json", "config.txt"):
        assert _get(app, f"/collections/{name}/compact", 400).json()["code"] == "bad_request"
    _get(app, "/collections/Missing.json/compact", 404)


def _patch(app, body, status=200):
    answer = app.client.patch("/api/v1/preferences", json=body, headers=WEB)
    assert answer.status_code == status, answer.text
    return answer.json()


def test_last_choices_merge_and_can_be_forgotten(app):
    assert _get(app, "/preferences").json()["collection"] is None
    _patch(app, {"collection": "Mine.json", "cards": {"owned": True, "sort": "-price"}})
    _patch(app, {"owned_from": "all"})
    _patch(app, {"cards": {"view": "printings"}, "decks": {"banlist": "TCG"}})
    _patch(app, {"sets": {"size": "small"}})
    _patch(app, {"sets": {"sort": "-cards"}})
    _patch(app, {"cards": {"look": "list", "near_mint": True}, "decks": {"storage": "Box"}, "recent_storages": ["Box", "Binder"]})
    assert _get(app, "/preferences").json() == {
        "collection": "Mine.json", "former_collections": [], "replaced_collection": None, "owned_from": "all", "cards": {"owned": True, "view": "printings", "sort": "-price", "look": "list",
                                              "near_mint": True, "scans": None, "prices": None},
        "decks": {"banlist": "TCG", "storage": "Box"}, "sets": {"size": "small", "sort": "-cards"},
        "recent_storages": ["Box", "Binder"],
        "new_copies": {"language": None, "condition": None, "first_edition": None, "storage": None},
        "guest": None, "choices": {}}
    assert _patch(app, {"collection": None, "cards": {"owned": None}})["cards"]["owned"] is None


def test_pages_remember_choices_of_their_own(app):
    _patch(app, {"choices": {"storages.sort": "-name", "add.first_edition": True, "add.update": ["language", "storage"]}})
    assert _patch(app, {"choices": {"storages.sort": "copies", "add.first_edition": None}})["choices"] == {
        "storages.sort": "copies", "add.update": ["language", "storage"]}
    for refused in ({"Storages": "x"}, {"a.b": {"c": 1}}, {"a.b": "x" * 201}, {"a.b": 1.5}, {f"a.{n}": n for n in range(201)}):
        _patch(app, {"choices": refused}, 422)
    for start in (0, 150):
        _patch(app, {"choices": {f"many.n{n}": n for n in range(start, start + 150)}})
    kept = _get(app, "/preferences").json()["choices"]
    assert len(kept) == 200 and "many.n299" in kept and "storages.sort" not in kept  # the oldest are forgotten


def test_last_choices_refuse_what_they_do_not_know(app):
    _patch(app, {"theme": "x"}, 422)
    _patch(app, {"owned_from": "some"}, 422)
    _patch(app, {"cards": {"sort": "<script>"}}, 422)
    _patch(app, {"recent_storages": ["A", "B", "C", "D"]}, 422)
    _patch(app, {"collection": "../config.json"}, 400)
    assert _get(app, "/preferences").json()["collection"] is None


@pytest.mark.parametrize("content", ["not json", "[]", json.dumps({"collection": 5, "old": 1, "cards": {"owned": True}})])
def test_a_damaged_or_older_file_is_no_failure(app, tmp_path, content):
    (tmp_path / "data").mkdir(exist_ok=True)
    (tmp_path / "data" / "preferences.json").write_text(content)
    body = _get(app, "/preferences").json()
    assert body["collection"] is None and body["cards"]["owned"] in (None, True)


def test_scopes_and_sign_in(app):
    stranger = app.browser(signed_in=False)
    for address in ("/app/manifest", "/app/vocabulary", "/preferences", "/collections/Mine.json/compact"):
        assert stranger.get("/api/v1" + address).status_code == 401
    reader = app.bearer("read")
    assert stranger.get("/api/v1/app/manifest", headers=reader).status_code == 200
    assert stranger.patch("/api/v1/preferences", json={}, headers=reader).status_code == 403
    assert app.client.patch("/api/v1/preferences", json={}).status_code == 403  # the cookie alone is not enough


@pytest.mark.parametrize("error", [OSError("offline"), requests.ConnectionError("offline")])
def test_a_new_installation_without_internet_says_what_is_missing(app, monkeypatch, error):
    async def fails(_language="en"):
        raise error

    monkeypatch.setattr(app.catalog, "load_card_database", fails)
    answer = app.client.get("/api/v1/app/manifest")
    assert answer.status_code == 503 and answer.json()["code"] == "no_catalog"
    assert "internet" in answer.json()["detail"]


def test_a_set_with_the_code_of_another_one_has_its_own_cover():
    main = {"id": "AAA~alpha", "code": "AAA", "name": "Alpha", "primary": True, "date": "2020-01-01", "names": ["First name"]}
    prize = {"id": "AAA~prize", "code": "AAA", "name": "Prize", "primary": False, "date": "2009-01-01"}
    names = {"Prize": "AAA~prize", "Alpha": "AAA", "First name": "AAA", "Alpha: Deluxe": "AAA", "Unknown one": None}
    cards = [ApiCard(id=1, name="Test", type="Normal Monster", frameType="normal", desc="", card_sets=[
        {"set_name": name, "set_code": f"AAA-EN{at:03}", "set_rarity": "Common"} for at, name in enumerate(names)])]
    sets = app_data.printing_columns(cards, [main, prize])["sets"]
    assert {one["name"]: one["cover"] for one in sets} == names
    assert {one["code_released"] for one in sets} == {"2020-01-01"}  # that of the main set, whatever comes last in the list
    assert {one["cover"] for one in app_data.printing_columns(cards, [])["sets"]} == {"AAA"}  # the list is not here yet


def test_a_hand_price_of_a_copy_the_catalog_lacks_is_listed_before_any_collected_price(app, monkeypatch):
    stamp = {"Demo.json": "1"}
    owned = [CardRef(1, "XXX-EN777", "Common", None, "v-own")]
    prices = ShownPrices(app.pricing, owned=lambda: owned, owned_stamp=lambda: dict(stamp))
    monkeypatch.setattr(routes_app, "data", app_data.AppData(app.catalog, prices))
    app.pricing.daily_pricing = {"1": {"v-own": {"cardmarket": {"2026-01-02": 77.77}}}}

    def listed():
        body = _get(app, f"/app/prices/{_get(app, '/app/manifest').json()['prices']['version']}").json()["unlisted"]
        return list(zip(body["code"], body["cents"]))

    assert listed() == [("XXX-EN777", 7777)]
    # A copy added later, whose price was recorded before, is listed as well.
    app.pricing.daily_pricing["1"]["v-new"] = {"cardmarket": {"2026-01-02": 5.0}}
    owned.append(CardRef(1, "XXX-EN778", "Common", None, "v-new"))
    stamp["Demo.json"] = "2"
    assert listed() == [("XXX-EN777", 7777), ("XXX-EN778", 500)]
