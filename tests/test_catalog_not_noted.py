"""A change whose way back cannot be written down is not made, from every place that changes the card database."""

import copy
import io

import pytest
from PIL import Image

from src.api import common, routes_db, routes_pictures
from src.api.errors import install_error_handlers
from src.services import card_pictures, catalog_edits
from src.services.yugipedia_service import yugipedia_service
from tests.test_catalog_auto import env  # noqa: F401 (fixtures)
from tests.test_catalog_base import _base, _view, run
from tests.test_catalog_edits import api, hand  # noqa: F401 (fixtures)


def _state(hand):  # noqa: F811
    run(hand.service.fetch_all_sets())
    doc = hand.service.overlay.language("en")
    return (_view(hand.service), _base(hand.service), doc.get("cards"), doc.get("set_rules"),
            copy.deepcopy(hand.service._set_registry), sorted(hand.service._sets_cache))


@pytest.fixture
def full(api, hand, monkeypatch, tmp_path):  # noqa: F811
    """The pages of the other site, the picture folder, and a disk that takes no note of a way back."""
    install_error_handlers(api.app)
    (tmp_path / "pictures").mkdir()
    monkeypatch.setattr(card_pictures.image_manager, "images_dir", str(tmp_path / "pictures"))
    for module in (common, routes_pictures):
        monkeypatch.setattr(module, "ygo_service", hand.service)
    api.app.include_router(routes_pictures.router)
    printing = {"set_code": "OMG-EN001", "set_rarity": "Common", "set_name": "Omega"}

    async def set_page(_):
        return {"name": "Omega", "code": "OMG", "date": "2001-02-03", "cards": [
            {"name": "First Dragon", **printing}, {"name": "Newcomer", **printing, "set_code": "OMG-EN002"}]}

    async def card_page(_):
        return {"name": "Newcomer", "type": "Spell Card", "desc": "Text", "sets": [printing]}

    async def card_data(_):
        return {"name": "Newcomer", "type": "Spell Card", "desc": "Text"}

    def disk_full(*_, **__):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(routes_db, "_page_of_set", set_page)
    monkeypatch.setattr(routes_db, "_page_of_card", card_page)
    monkeypatch.setattr(yugipedia_service, "get_card_data_by_name", card_data)
    monkeypatch.setattr(catalog_edits, "write_json", disk_full)

    picture = io.BytesIO()
    Image.new("RGB", (400, 580), "red").save(picture, "PNG")
    requests = {
        "set import": lambda: api.post("/api/v1/db/import/set", json={"url": "https://yugipedia.test/set"}),
        "card import": lambda: api.post("/api/v1/db/import/card", json={"url": "https://yugipedia.test/card"}),
        "artwork": lambda: api.post("/api/v1/db/cards/1/artworks", data={"variant_id": hand.printing(1, "BET-001")},
                                    files={"file": ("a.png", picture.getvalue(), "image/png")}),
    }
    return requests, tmp_path / "pictures", disk_full


@pytest.mark.parametrize("what", ["set import", "card import", "artwork"])
def test_the_reason_is_said_and_nothing_half_done_stays(full, hand, what):  # noqa: F811
    requests, pictures, _ = full
    before = _state(hand)
    answer = requests[what]()
    assert answer.status_code == 409 and "Nothing was changed" in answer.text, answer.text
    assert _state(hand) == before and list(pictures.iterdir()) == []


@pytest.mark.parametrize("fails", ["own changes", "card database"])
def test_if_it_cannot_be_taken_back_either_it_says_what_stands(full, hand, monkeypatch, caplog, fails):  # noqa: F811
    requests, _, disk_full = full
    if fails == "own changes":
        real = hand.service.overlay.update
        monkeypatch.setattr(hand.service.overlay, "update", lambda language, mutate, summary=None:
                            disk_full() if summary.startswith("Not made") else real(language, mutate, summary=summary))
    else:
        async def no_save(*_):
            disk_full()

        real_note = hand.edits._note

        def note(record):
            monkeypatch.setattr(hand.service, "save_card_database", no_save)  # from the taking back on
            real_note(record)

        monkeypatch.setattr(hand.edits, "_note", note)
    answer = requests["card import"]()
    said = {"own changes": "The change is saved, but Undo cannot take it back", "card database": "may still show"}[fails]
    assert answer.status_code == 409 and said in answer.text, answer.text
    assert "could not be taken back" in caplog.text
