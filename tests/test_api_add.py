"""The lists of structure and starter decks for adding by hand."""

import pytest

from src.api import common
from src.services.yugipedia_service import DeckCard, StructureDeck
from tests.web_helpers import server  # noqa: F401


@pytest.fixture
def lists(server, monkeypatch):  # noqa: F811
    known = {"decks": [StructureDeck(1, "Lantern Strike"), StructureDeck(2, "Starter Deck: Azure", "STARTER"), StructureDeck(3, "Old Box", "PRECON")],
             "main": [DeckCard("SDX-EN001", "Test Dragon", "Common", 3), DeckCard("SDX-EN002", "Test Trap", "Rare", 0)]}

    async def decks():
        return known["decks"]

    async def cards(title):
        known["asked"] = title
        return {"main": known["main"], "bonus": [DeckCard("SDX-ENS01", "Bonus", "Common", 1)]}

    monkeypatch.setattr(common.yugipedia_service, "get_all_decks", decks)
    monkeypatch.setattr(common.yugipedia_service, "get_deck_list", cards)
    known["client"] = server.browser()
    return known


def test_decks_and_their_cards_without_bonus_cards(lists):
    answer = lists["client"].get("/api/v1/add/decks").json()
    assert [deck["kind"] for deck in answer["decks"]] == ["structure", "starter", "other"]
    answer = lists["client"].get("/api/v1/add/decks/cards", params={"title": "Starter Deck: Azure"}).json()
    assert lists["asked"] == "Starter Deck: Azure"
    assert answer["cards"] == [{"set_code": "SDX-EN001", "name": "Test Dragon", "rarity": "Common", "quantity": 3}]


def test_no_list_is_an_error_and_not_an_empty_deck(lists):
    lists["decks"], lists["main"] = [], []
    for path in ("/api/v1/add/decks", "/api/v1/add/decks/cards?title=Azure"):
        answer = lists["client"].get(path)
        assert answer.status_code == 502 and "Yugipedia" in answer.json()["detail"]
