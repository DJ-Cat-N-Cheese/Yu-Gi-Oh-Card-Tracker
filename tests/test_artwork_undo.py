"""Adding an artwork on the card page can be taken back, whether it is a printing of its own or replaces another."""

import io

import pytest
from PIL import Image

from src.api import common, routes_pictures
from src.services import card_pictures
from tests.test_catalog_auto import env  # noqa: F401
from tests.test_catalog_base import _view
from tests.test_catalog_edits import _ok, api, hand  # noqa: F401


@pytest.mark.parametrize("replace", ["true", "false"])
def test_an_added_artwork_can_be_taken_back(api, hand, tmp_path, monkeypatch, replace):  # noqa: F811
    monkeypatch.setattr(card_pictures.image_manager, "images_dir", str(tmp_path / "pictures"))
    (tmp_path / "pictures").mkdir()
    for module in (common, routes_pictures):
        monkeypatch.setattr(module, "ygo_service", hand.service)
    api.app.include_router(routes_pictures.router)
    data = io.BytesIO()
    Image.new("RGB", (400, 580), "red").save(data, "PNG")
    before = _view(hand.service)
    added = _ok(api.post("/api/v1/db/cards/1/artworks", data={"variant_id": hand.printing(1, "BET-001"), "replace": replace},
                         files={"file": ("a.png", data.getvalue(), "image/png")}))
    there = [one for one in _view(hand.service)[1]["card_sets"] if one.get("card_image_id") == added["picture_id"]]
    assert len(there) == 1 and len(_view(hand.service)[1]["card_sets"]) == len(before[1]["card_sets"]) + (replace == "false")
    assert _ok(api.post(f"/api/v1/db/edits/{added['undo_id']}/undo"))["summary"] == "Artwork added"
    assert _view(hand.service) == before
    assert api.post(f"/api/v1/db/edits/{added['undo_id']}/undo").status_code == 409


def test_unreadable_own_changes_of_the_catalog_refuse_the_artwork_and_leave_no_picture(api, hand, tmp_path, monkeypatch):  # noqa: F811
    from src.services import catalog_overlay, updates

    folder = tmp_path / "pictures"
    folder.mkdir()
    monkeypatch.setattr(card_pictures.image_manager, "images_dir", str(folder))
    for module in (common, routes_pictures):
        monkeypatch.setattr(module, "ygo_service", hand.service)

    async def refuse(*_):
        raise catalog_overlay.OverlayError("Your own changes cannot be read")

    monkeypatch.setattr(updates.catalog_updates.edits, "change", refuse)
    api.app.include_router(routes_pictures.router)
    data = io.BytesIO()
    Image.new("RGB", (400, 580), "red").save(data, "PNG")
    answer = api.post("/api/v1/db/cards/1/artworks", data={"variant_id": hand.printing(1, "BET-001")}, files={"file": ("a.png", data.getvalue(), "image/png")})
    assert answer.status_code == 409 and "cannot be read" in answer.text
    assert list(folder.iterdir()) == []
