"""The lists of structure and starter decks for adding by hand."""

import asyncio
from datetime import timedelta

import pytest

from src.api import common
from src.services import deck_lists, sources
from src.services.yugipedia_service import DeckCard, StructureDeck
from tests.web_helpers import server  # noqa: F401


@pytest.fixture
def lists(server, monkeypatch):  # noqa: F811
    known = {"decks": [StructureDeck(1, "Lantern Strike"), StructureDeck(2, "Starter Deck: Azure", "STARTER"), StructureDeck(3, "Old Box", "PRECON")],
             "main": [DeckCard("SDX-EN001", "Test Dragon", "Common", 3), DeckCard("SDX-EN002", "Test Trap", "Rare", 0)], "questions": 0}

    async def decks(missed=None):
        if known.get("silent"):
            missed.append("all")
            return []
        known["questions"] += 1
        return known["decks"]

    async def cards(title):
        if known.get("silent"):
            return {"main": [], "bonus": []}
        known["asked"], known["questions"] = title, known["questions"] + 1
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


def _both(lists):
    client = lists["client"]
    return [client.get(path).json() for path in ("/api/v1/add/decks", "/api/v1/add/decks/cards?title=Lantern Strike")]


def test_the_list_and_every_opened_deck_are_kept_and_need_no_connection(lists):
    first = _both(lists)
    assert lists["questions"] == 2
    lists["silent"] = True
    assert _both(lists) == first and lists["questions"] == 2
    assert lists["client"].get("/api/v1/add/decks/cards?title=Never opened").status_code == 502


def test_old_lists_show_at_once_and_are_asked_for_again_in_the_background(lists, monkeypatch):
    service, now = common.yugipedia_service, sources.now()

    async def look():
        shown = [deck.title for deck in await deck_lists.decks(service)], [card.code for card in await deck_lists.cards(service, "Lantern Strike")]
        await asyncio.gather(*deck_lists._running)
        return shown

    first = asyncio.run(look())
    lists["decks"], lists["main"] = lists["decks"][:1], lists["main"][:1]
    monkeypatch.setattr(sources, "now", lambda: now + timedelta(days=6))
    assert asyncio.run(look()) == first and lists["questions"] == 2
    monkeypatch.setattr(sources, "now", lambda: now + timedelta(days=8))
    lists["silent"] = True
    assert asyncio.run(look()) == first and asyncio.run(look()) == first  # what is kept stays without an answer
    lists["silent"] = False
    deck_lists._asked.clear()  # an hour later
    assert asyncio.run(look()) == first and lists["questions"] == 4
    assert asyncio.run(look()) == (["Lantern Strike"], ["SDX-EN001"]) and lists["questions"] == 4


def test_half_a_list_is_shown_but_not_kept(lists, monkeypatch):
    whole = lists["decks"]

    async def half(missed=None):
        missed.append("Category:TCG_Starter_Decks")
        return whole[:1]

    monkeypatch.setattr(common.yugipedia_service, "get_all_decks", half)
    assert len(asyncio.run(deck_lists.decks(common.yugipedia_service))) == 1
    assert deck_lists._read()["decks"] is None
