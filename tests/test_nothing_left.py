"""No test sees what another one left, see ``nothing_left.py``. The two tests here are the same: whichever comes second would fail."""

import os

import pytest

from src.services import auth_middleware, exchange_rates, updates
from src.services.scanning import _older_queue
from src.services.ygo_api import ygo_service


@pytest.mark.parametrize("turn", ["first", "second"])
def test_files_services_and_modules_are_as_at_the_start(turn, monkeypatch):
    assert not os.path.exists("data/preferences.json") and not hasattr(ygo_service, "left") and "xx" not in ygo_service._cards_cache
    assert not hasattr(updates.price_book, "left") and exchange_rates.exchange_rates is not None and _older_queue.cache_info().currsize == 0
    assert not auth_middleware._CORRELATION_OWNERS
    auth_middleware._CORRELATION_OWNERS["left"] = turn
    os.makedirs("data", exist_ok=True)
    with open("data/preferences.json", "w", encoding="utf-8") as handle:
        handle.write("{}")
    ygo_service.left = updates.price_book.left = turn
    ygo_service._cards_cache["xx"] = []
    exchange_rates.exchange_rates = None
    _older_queue()
    monkeypatch.setattr(ygo_service, "load_card_database", None)  # undone before the service is put back
    os.makedirs("elsewhere")
    os.chdir("elsewhere")
