"""The small pictures of owned cards are fetched once in the background."""

import asyncio
from types import SimpleNamespace

import pytest

from src.services.image_manager import image_manager
from src.web import media, owned_pictures
from tests.api_coverage_helpers import make_card


@pytest.fixture
def owned(tmp_path, monkeypatch):
    """Card 7 with its other artwork 8, card 9 whose picture is here, and a file that cannot be read."""
    monkeypatch.setattr(image_manager, "images_dir", str(tmp_path))
    (tmp_path / "9.jpg").write_bytes(b"here")
    cards = [SimpleNamespace(card_id=7, variants=[SimpleNamespace(image_id=8), SimpleNamespace(image_id=None)]),
             SimpleNamespace(card_id=9, variants=[SimpleNamespace(image_id=9)])]

    def load(name):
        if name == "Bad.json":
            raise ValueError(name)
        return SimpleNamespace(cards=cards)

    async def nothing():
        return []

    monkeypatch.setattr(owned_pictures, "persistence", SimpleNamespace(list_collections=lambda: ["Bad.json", "Mine.json"], load_collection=load))
    monkeypatch.setattr(owned_pictures, "ygo_service", SimpleNamespace(load_card_database=nothing, get_card_index=lambda: {card.id: card for card in (make_card(7, "A", alt_image=8), make_card(9, "B"))}))
    monkeypatch.setattr(owned_pictures, "PAUSE_SECONDS", 0)
    return cards


@pytest.mark.asyncio
async def test_only_missing_small_pictures_of_owned_cards_are_fetched(owned, monkeypatch):
    asked = []

    async def fetch(image_id):
        asked.append(image_id)
        return "there"

    monkeypatch.setattr(media, "small_picture", fetch)
    assert await owned_pictures.fetch_missing() == 2
    assert asked == [7, 8]


@pytest.mark.asyncio
async def test_cards_without_an_address_are_not_failures_of_the_source(owned, monkeypatch):
    for number in range(100, 120):  # in the file before card 7, and not in the catalog
        owned.insert(0, SimpleNamespace(card_id=number, variants=[]))

    async def fetch(image_id):
        return "there"

    monkeypatch.setattr(media, "small_picture", fetch)
    assert await owned_pictures.fetch_missing() == 2


@pytest.mark.asyncio
async def test_it_gives_up_when_the_source_is_away(owned, monkeypatch):
    asked = []
    more = {number: make_card(number, f"Card {number}") for number in range(100, 120)}
    owned.extend(SimpleNamespace(card_id=number, variants=[]) for number in more)
    monkeypatch.setattr(owned_pictures.ygo_service, "get_card_index", lambda: more)

    async def fails(image_id):
        asked.append(image_id)

    monkeypatch.setattr(media, "small_picture", fails)
    assert await owned_pictures.fetch_missing() == 0
    assert len(asked) == owned_pictures.MOST_FAILURES


@pytest.mark.asyncio
async def test_nothing_starts_where_updates_are_switched_off(monkeypatch):
    monkeypatch.setenv("OPENYUGI_AUTO_UPDATES", "off")
    await owned_pictures.start()
    assert owned_pictures._task is None
    await owned_pictures.stop()


@pytest.mark.asyncio
async def test_stopping_waits_for_the_picture_that_is_on_its_way(owned, monkeypatch):
    asked, written = asyncio.Event(), []

    async def fetch(image_id):
        asked.set()
        await asyncio.sleep(0.05)
        written.append(image_id)
        return "there"

    monkeypatch.setattr(media, "small_picture", fetch)
    task = asyncio.ensure_future(owned_pictures.fetch_missing())
    await asked.wait()
    task.cancel()
    await asyncio.wait({task})
    assert task.cancelled() and written == [7]
