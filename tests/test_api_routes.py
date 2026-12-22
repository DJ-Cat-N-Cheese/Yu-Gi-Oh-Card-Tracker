import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api import common, routes, routes_collections
from src.api.auth import Principal, get_principal
from src.core.models import ApiCard, ApiCardImage, ApiCardSet, Collection, StorageDefinition
from src.core.persistence import PersistenceManager
from src.services import updates


@pytest.fixture
def api_client(tmp_path, monkeypatch):
    collections_dir = tmp_path / "collections"
    changelogs_dir = tmp_path / "changelogs"
    collections_dir.mkdir()
    changelogs_dir.mkdir()

    test_persistence = PersistenceManager(data_dir=str(collections_dir), decks_dir=str(tmp_path / "decks"))
    monkeypatch.setattr(common, "persistence", test_persistence)
    monkeypatch.setattr(common.changelog_manager, "data_dir", str(changelogs_dir))

    card = ApiCard(
        id=1,
        name="Blue-Eyes White Dragon",
        type="Normal Monster",
        frameType="normal",
        desc="Legendary dragon.",
        race="Dragon",
        attribute="LIGHT",
        archetype="Blue-Eyes",
        card_images=[
            ApiCardImage(
                id=1,
                image_url="https://example.test/card.jpg",
                image_url_small="https://example.test/card-small.jpg",
            )
        ],
        card_sets=[
            ApiCardSet(
                set_name="Legend of Blue Eyes White Dragon",
                set_code="LOB-001",
                set_rarity="Ultra Rare",
                card_image_id=1,
            )
        ],
    )

    async def load_card_database(language: str = "en"):
        return [card]

    monkeypatch.setattr(common.ygo_service, "load_card_database", load_card_database)
    # Route behavior is tested on an isolated app; main.app's authentication
    # boundary is covered separately in test_auth.py.
    test_app = FastAPI()
    test_app.include_router(routes.router)
    # Scope enforcement is covered in test_api_keys.py; act as the session owner here.
    test_app.dependency_overrides[get_principal] = lambda: Principal(kind="user", name="admin", scope="admin")
    return TestClient(test_app)


def test_list_collections(api_client):
    common.persistence.save_collection(Collection(name="Test"), "test.json")

    response = api_client.get("/api/v1/collections")

    assert response.status_code == 200
    assert response.json() == {"collections": ["test.json"]}


def test_get_collection(api_client):
    common.persistence.save_collection(Collection(name="Test"), "test.json")

    response = api_client.get("/api/v1/collections/test.json")

    assert response.status_code == 200
    assert response.json()["name"] == "Test"
    assert response.json()["cards"] == []


def test_add_card(api_client):
    common.persistence.save_collection(
        Collection(name="Test", storage_definitions=[StorageDefinition(name="Binder A")]), "test.json"
    )

    response = api_client.post(
        "/api/v1/collections/test.json/cards",
        json={
            "card_id": 1,
            "set_code": "LOB-001",
            "rarity": "Ultra Rare",
            "quantity": 2,
            "language": "EN",
            "condition": "Near Mint",
            "first_edition": True,
            "storage_location": "Binder A",
            "image_id": 1,
        },
    )

    assert response.status_code == 201
    collection = response.json()["collection"]
    assert collection["cards"][0]["card_id"] == 1
    assert collection["cards"][0]["variants"][0]["entries"][0]["quantity"] == 2


def test_set_quantity(api_client):
    common.persistence.save_collection(Collection(name="Test"), "test.json")
    api_client.post(
        "/api/v1/collections/test.json/cards",
        json={
            "card_id": 1,
            "set_code": "LOB-001",
            "rarity": "Ultra Rare",
            "quantity": 2,
            "language": "EN",
            "condition": "Near Mint",
            "first_edition": False,
            "image_id": 1,
        },
    )

    response = api_client.patch(
        "/api/v1/collections/test.json/cards/1",
        json={
            "card_id": 1,
            "set_code": "LOB-001",
            "rarity": "Ultra Rare",
            "quantity": 5,
            "language": "EN",
            "condition": "Near Mint",
            "first_edition": False,
            "image_id": 1,
        },
    )

    assert response.status_code == 200
    assert response.json()["collection"]["cards"][0]["variants"][0]["entries"][0]["quantity"] == 5


def test_delete_card(api_client):
    common.persistence.save_collection(Collection(name="Test"), "test.json")
    api_client.post(
        "/api/v1/collections/test.json/cards",
        json={
            "card_id": 1,
            "set_code": "LOB-001",
            "rarity": "Ultra Rare",
            "quantity": 1,
            "language": "EN",
            "condition": "Near Mint",
            "first_edition": False,
            "image_id": 1,
        },
    )

    response = api_client.delete("/api/v1/collections/test.json/cards/1")

    assert response.status_code == 200
    assert response.json()["collection"]["cards"] == []


def test_search_card_db(api_client):
    response = api_client.get("/api/v1/db/cards", params={"name": "blue-eyes", "race": "dragon"})

    assert response.status_code == 200
    assert response.json()[0]["id"] == 1


def test_cards_with_a_printing_from_one_source_can_be_listed(api_client, monkeypatch):
    def card(number, source):
        printing = ApiCardSet(set_name="Test", set_code=f"TST-EN00{number}", set_rarity="Common", one_source=source)
        return ApiCard(id=number, name=f"Card {number}", type="Spell Card", frameType="spell", desc="", card_sets=[printing])

    async def load(*_, **__):
        return [card(1, None), card(2, "yugipedia")]

    monkeypatch.setattr("src.api.routes_db.ygo_service.load_card_database", load)
    found = api_client.get("/api/v1/db/cards", params={"one_source": True}).json()
    assert [(c["id"], c["card_sets"][0]["one_source"]) for c in found] == [(2, "yugipedia")]


async def _just_do(language, summary, work):
    return await work(), None


def test_import_card_from_yugipedia(api_client, monkeypatch):
    async def get_card_details(url: str):
        return {"name": "Imported Card", "sets": [{"set_code": "IMP-001"}]}

    async def import_from_yugipedia(card_data, selected_sets, language: str = "en"):
        assert selected_sets == [{"set_code": "IMP-001"}]
        return True, "Imported card"

    monkeypatch.setattr(common.yugipedia_service, "get_card_details", get_card_details)
    monkeypatch.setattr(common.ygo_service, "import_from_yugipedia", import_from_yugipedia)
    monkeypatch.setattr(updates.catalog_updates.edits, "change", _just_do)

    response = api_client.post("/api/v1/db/import/card", json={"url": "https://yugipedia.test/card"})

    assert response.status_code == 200
    assert response.json() == {"success": True, "message": "Imported card", "undo_id": None, "warnings": []}


def test_import_set_from_yugipedia(api_client, monkeypatch):
    async def get_set_details(url: str):
        return {"name": "Imported Set", "code": "IMP", "cards": [{"name": "Imported Card"}]}

    async def import_set_from_yugipedia(set_data, language: str = "en"):
        assert set_data["code"] == "IMP"
        return True, "Imported set"

    monkeypatch.setattr(common.yugipedia_service, "get_set_details", get_set_details)
    monkeypatch.setattr(common.ygo_service, "import_set_from_yugipedia", import_set_from_yugipedia)
    monkeypatch.setattr(updates.catalog_updates.edits, "change", _just_do)

    response = api_client.post("/api/v1/db/import/set", json={"url": "https://yugipedia.test/set"})

    assert response.status_code == 200
    assert response.json() == {"success": True, "message": "Imported set", "undo_id": None, "warnings": []}
