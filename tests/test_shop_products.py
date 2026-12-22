"""Finding sealed products and sets, and the back of a card. All products and sets here are invented."""

import gzip
import io
import json
import os
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from src.services import image_manager as pictures
from src.services import remote_picture, sources
from src.services.sealed.shop_products import ShopProducts, search
from src.services.sources import SourceStore

SETS = [{"id": "LNTR~lantern-dawn", "code": "LNTR", "name": "Lantern Dawn", "date": "2020-05-01", "count": 100, "image": "https://example.test/x.jpg"},
        {"id": "LNTR~lantern-dawn-special-edition", "code": "LNTR", "name": "Lantern Dawn: Special Edition", "date": "2020-06-01", "count": "8", "image": ""},
        {"id": "SDIR~structure-deck-iron", "code": "SDIR", "name": "Structure Deck: Iron Golem", "date": "2999-01-01", "count": None},
        {"id": "TWNA~twin", "code": "TWNA", "name": "Twin", "date": None}, {"id": "TWNB~twin", "code": "TWNB", "name": "Twin", "date": "0000-00-00"}]
SEALED = [(1, "Lantern Dawn Booster Box", "Yugioh Display"), (2, "Lantern Dawn Booster", "Yugioh Booster"),
          (3, "Lantern Dawn Case (12 Booster Boxes)", "Yugioh Display"), (4, "Lantern Dawn (Korean) Booster Box", "Yugioh Display"),
          (5, "Lantern Dawn Booster Box (18 Booster)", "Yugioh Display"), (6, "Twin Booster Box", "Yugioh Display"),
          (7, "Regional Ticket", "Yugioh Event Tickets"), (8, "Structure Deck: Iron Golem", "Yugioh Structure Deck")]
THEIRS = [[80, 1, "Iron Golem Structure Deck", None, None], [81, 1, "Iron Golem", "SDIR-EN001", "Common"], [82, 2, "Lantern Dawn - Booster Pack", None, None],
          [83, 2, "Lantern Tin", None, None], [84, 2, "Lantern Token", None, None]]


@pytest.fixture
def store(tmp_path):
    folder = tmp_path / "sources"
    folder.mkdir()

    def write(name, value):
        (folder / f"{name}.json.gz").write_bytes(gzip.compress(json.dumps(value).encode()))

    write("cardmarket_sealed", {"products": [{"idProduct": n, "name": name, "categoryName": kind, "idExpansion": 9} for n, name, kind in SEALED]})
    write("tcgplayer_products", {"products": THEIRS, "sets": {"1": "Structure Deck: Iron Golem", "2": "Lantern Dawn"}})
    return SourceStore(str(folder))


def test_only_what_the_name_or_the_list_says(store):
    found = {p.id: p for p in ShopProducts(lambda: store).all(SETS)}
    assert set(found) == {"cm-1", "cm-2", "cm-3", "cm-4", "cm-5", "cm-6", "cm-8", "tcg-83"}  # not the ticket, a card, a token, or one twice
    assert {key: p.type for key, p in found.items() if key != "cm-6"} == {
        "cm-1": "booster_box", "cm-2": "booster_pack", "cm-3": "case", "cm-4": "booster_box", "cm-5": "booster_box", "cm-8": "structure_deck", "tcg-83": "tin"}
    assert (found["cm-1"].set_code, found["cm-1"].set_name, found["cm-1"].packs_per_box) == ("LNTR", "Lantern Dawn", None)
    assert found["cm-5"].packs_per_box == 18 and found["cm-3"].boxes_per_case == 12
    assert found["cm-4"].foreign and found["cm-4"].set_code is None  # the Korean set is another one
    assert found["cm-6"].set_code is None  # two sets have this name
    assert found["cm-8"].external_ids == {"cardmarket": "8", "tcgplayer": "80"} and found["cm-8"].set_code == "SDIR"


def test_search(store):
    listed = ShopProducts(lambda: store).all(SETS)
    assert [p.id for p in search(listed, "lant boo")] == ["cm-2", "cm-1", "cm-3", "cm-5", "cm-4"]
    assert [p.id for p in search(listed, "lntr", kind="booster_pack")] == ["cm-2"] == [p.id for p in search(listed, set_code="lntr", kind="booster_pack")]
    assert search(listed, "lantern golem") == []


def test_the_lists_are_read_again_after_an_update(store):
    shop, count = ShopProducts(lambda: store), []
    read = store.read
    store.read = lambda *a: count.append(a) or read(*a)
    shop.all(SETS), shop.all(SETS)
    assert len(count) == 2
    store.write("cardmarket_sealed", b'{"products": []}')
    assert "cm-1" not in {p.id for p in shop.all(SETS)}


@pytest.fixture
def api(store, monkeypatch, tmp_path):
    from src.api import routes_db, routes_sealed
    from src.api.auth import get_principal

    async def sets():
        return SETS

    catalog = SimpleNamespace(get_all_sets_info=sets)
    monkeypatch.setattr(routes_db, "ygo_service", catalog)
    monkeypatch.setattr(routes_sealed, "ygo_service", catalog)
    monkeypatch.setattr(routes_sealed, "shop_products", ShopProducts(lambda: store))
    own = {"sp-1": SimpleNamespace(id="sp-1", external_ids={"cardmarket": "2"})}
    monkeypatch.setattr(routes_sealed.products, "product_service", SimpleNamespace(ledger=SimpleNamespace(records=lambda *_: own)))
    app = FastAPI()
    app.dependency_overrides[get_principal] = lambda: SimpleNamespace(scope="read")
    app.include_router(routes_db.router)
    app.include_router(routes_sealed.router)
    return TestClient(app)


def test_products_over_http(api, store):
    answer = api.get("/api/v1/catalog/products", params={"q": "lantern boo", "set": "LNTR", "limit": 2}).json()
    assert answer["ready"] and answer["total"] == 4 and [p["id"] for p in answer["items"]] == ["cm-2", "cm-1"]
    assert answer["items"][0]["known_as"] == "sp-1" and answer["items"][1]["known_as"] is None
    assert api.get("/api/v1/catalog/products", params={"type": "tin"}).json()["items"][0]["id"] == "tcg-83"
    assert api.get("/api/v1/catalog/products", params={"type": "car"}).status_code == 422
    for name in ("cardmarket_sealed", "tcgplayer_products"):
        os.remove(store.document_path(name))
    assert api.get("/api/v1/catalog/products").json() == {"ready": False, "total": 0, "items": []}


def test_sets_over_http(api):
    found = {s["id"]: s for s in api.get("/api/v1/db/sets").json()}
    assert [s["released"] for s in found.values()] == ["yes", "yes", "announced", "unknown", "unknown"]
    assert [s["kind"] for s in found.values()] == [None, "special_edition", "structure_deck", None, None]
    assert [s["picture"] for s in found.values()] == ["/media/sets/LNTR", None, None, None, None]
    assert found["LNTR~lantern-dawn-special-edition"]["count"] == 8
    ids = lambda **params: [s["id"] for s in api.get("/api/v1/db/sets", params=params).json()]  # noqa: E731
    assert ids(q="iron struct") == ids(q="sdi") == ids(released="announced") == ids(kind="structure_deck") == ["SDIR~structure-deck-iron"]


def _jpeg():
    held = io.BytesIO()
    Image.new("RGB", (42, 61), "brown").save(held, "PNG")
    return held.getvalue()


@pytest.mark.asyncio
async def test_the_card_back_is_fetched_once(tmp_path, monkeypatch):
    asked, answers = [], [remote_picture.PictureNotFetched("no"), b"<html>", _jpeg()]

    async def fetch(url):
        asked.append(url)
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(pictures, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(remote_picture, "fetch_picture", fetch)
    monkeypatch.setattr(sources, "source_enabled", lambda _: False)
    manager = pictures.image_manager
    assert await manager.ensure_card_back() is None and asked == []  # switched off
    monkeypatch.setattr(sources, "source_enabled", lambda _: True)
    assert await manager.ensure_card_back() is None and await manager.ensure_card_back() is None
    assert not (tmp_path / "img").exists() or not list((tmp_path / "img").iterdir())
    path = await manager.ensure_card_back()
    assert Image.open(path).size == (42, 61) and await manager.ensure_card_back() == path and len(asked) == 3
