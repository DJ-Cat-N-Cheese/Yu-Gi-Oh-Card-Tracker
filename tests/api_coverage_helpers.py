"""Shared fixtures for the API coverage tests (#571): an isolated app with the
area routers, a temp data directory, a small card database and a temp audit log."""

from __future__ import annotations

import os
from types import SimpleNamespace
from typing import Any, List

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.exceptions import HTTPException

from src.api import common, routes
from src.api.auth import Principal, get_principal
from src.api.errors import _changed_meanwhile, _http_error
from src.core.audit import audit
from src.core.models import ApiCard, ApiCardImage, ApiCardSet
from src.core.persistence import PersistenceManager
from src.core.seen import ChangedMeanwhile


def make_card(card_id: int, name: str, *, set_code: str = "LOB-001", rarity: str = "Ultra Rare",
              alt_image: int | None = None) -> ApiCard:
    images = [ApiCardImage(id=card_id, image_url="https://example.test/c.jpg", image_url_small="https://example.test/s.jpg")]
    if alt_image:
        images.append(ApiCardImage(id=alt_image, image_url="https://example.test/a.jpg",
                                   image_url_small="https://example.test/as.jpg"))
    return ApiCard(
        id=card_id, name=name, type="Normal Monster", frameType="normal", desc="Test card.",
        card_images=images,
        card_sets=[ApiCardSet(set_name="Test Set", set_code=set_code, set_rarity=rarity, card_image_id=card_id)],
    )


CARDS: List[ApiCard] = [
    make_card(1, "Blue-Eyes White Dragon", alt_image=1001),
    make_card(2, "Dark Magician", set_code="SDY-006", rarity="Ultra Rare"),
    make_card(3, "=HYPERLINK(evil)", set_code="EVL-001", rarity="Common"),
]


def build_env(tmp_path, monkeypatch) -> SimpleNamespace:
    """Point the API at a temp data dir and return the pieces tests need."""
    collections_dir = tmp_path / "collections"
    decks_dir = tmp_path / "decks"
    collections_dir.mkdir()
    decks_dir.mkdir()
    pm = PersistenceManager(data_dir=str(collections_dir), decks_dir=str(decks_dir))
    monkeypatch.setattr(common, "persistence", pm)
    monkeypatch.setattr(common.changelog_manager, "data_dir", str(tmp_path / "changelogs"))
    os.makedirs(tmp_path / "changelogs", exist_ok=True)

    async def load_card_database(language: str = "en"):
        return CARDS

    monkeypatch.setattr(common.ygo_service, "load_card_database", load_card_database)
    audit.set_directory(str(tmp_path / "audit"))
    return SimpleNamespace(pm=pm, tmp=tmp_path)


@pytest.fixture
def env(tmp_path, monkeypatch):
    environment = build_env(tmp_path, monkeypatch)
    yield environment
    audit.set_directory(None)


@pytest.fixture
def client(env) -> Any:
    app = FastAPI()
    app.include_router(routes.router)
    app.add_exception_handler(ChangedMeanwhile, _changed_meanwhile)
    app.add_exception_handler(HTTPException, _http_error)
    app.dependency_overrides[get_principal] = lambda: Principal(kind="user", name="admin", scope="admin")
    with TestClient(app) as test_client:
        yield test_client


def history(entity_type: str | None = None, entity_id: str | None = None) -> List[dict]:
    return audit.query(entity_type=entity_type, entity_id=entity_id, limit=500)["items"]


def picture(kind="PNG", **options):
    """A small whole picture of this format, as a file."""
    from io import BytesIO

    from PIL import Image

    data = BytesIO()
    Image.effect_noise((64, 48), 60).convert("RGB").save(data, kind, **options)
    return data.getvalue()
