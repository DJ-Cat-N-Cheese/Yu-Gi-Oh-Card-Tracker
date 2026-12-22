"""No request pretends to be a browser, and a site that refuses the app is left alone."""

import asyncio
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.services import banlist_service as bans
from src.services import deck_import_service as decks
from src.services import sources
from src.services.pricing_service import PricingService

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def own_status(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "SOURCES_DIR", str(tmp_path / "sources"))


class Session:
    """An aiohttp session that always gives the same answer and remembers the headers."""

    def __init__(self, status=403):
        self.status, self.seen = status, []

    def __call__(self, **_):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    def get(self, url, headers=None, **_):
        self.seen.append(headers)
        answer = SimpleNamespace(status=self.status, headers={}, charset="utf-8")

        async def text():
            return "Forbidden"

        answer.text = text

        class Context:
            async def __aenter__(self):
                return answer

            async def __aexit__(self, *_):
                return False

        return Context()


def test_no_source_file_contains_a_browser_name():
    found = [str(p) for p in (REPO / "src").rglob("*.py")
             if re.search(r"Mozilla/|AppleWebKit|Chrome/\d", p.read_text(encoding="utf-8"))]
    assert found == []


def test_a_refused_deck_page_is_asked_once(monkeypatch):
    session = Session()
    monkeypatch.setattr(decks.aiohttp, "ClientSession", session)
    for expected in ("403", "not asked again"):
        with pytest.raises(Exception, match=expected):
            asyncio.run(decks.fetch_ygoprodeck_deck("https://ygoprodeck.com/deck/test-1"))
    assert len(session.seen) == 1 and session.seen[0]["User-Agent"].startswith("OpenYuGi/")


@pytest.mark.parametrize("status", [401, 403])
def test_a_refused_price_page_is_asked_once(monkeypatch, tmp_path, status):
    session = Session(status)
    monkeypatch.setattr("src.services.pricing_service.aiohttp.ClientSession", session)
    service = PricingService(daily_pricing_file=str(tmp_path / "a.json"), offers_pricing_file=str(tmp_path / "b.json"))
    first, second = (asyncio.run(service.fetch_html_from_url("https://shop.example/card")) for _ in range(2))
    assert not first.ok and second.error_code == "HTTP_403_BLOCKED" and "not asked again" in second.message
    assert len(session.seen) == 1 and list(session.seen[0]) == ["User-Agent"]


def test_refused_ban_lists_are_reported_and_not_asked_again(monkeypatch, tmp_path):
    calls = []

    def get(url, headers=None, timeout=None):
        calls.append(url)
        assert headers["User-Agent"].startswith("OpenYuGi/") and timeout
        if "yugioh-card.com" in url:
            return SimpleNamespace(status_code=403, headers={}, text="")
        key = "ban_" + url.split("=")[-1]
        return SimpleNamespace(status_code=200, headers={}, json=lambda: {"data": [{"id": 1, "banlist_info": {key: "Banned"}}]})

    monkeypatch.setattr(bans, "requests", SimpleNamespace(get=get, head=get))
    monkeypatch.setattr(bans, "BANLIST_DIR", str(tmp_path / "bans"))
    service = bans.BanlistService()
    for _ in range(2):
        asyncio.run(service.fetch_default_banlists())
        assert len(service.problems) == 1 and "yugioh-card.com refused" in service.problems[0]
    assert sum("yugioh-card.com" in u for u in calls) == 1
    assert len(list((tmp_path / "bans").iterdir())) == 3  # the other lists were saved


def test_an_old_refusal_is_forgotten(monkeypatch):
    until = sources.remember_refusal("https://shop.example/a", 403)
    assert sources.refused_until("https://shop.example/b") == until
    assert sources.refused_until("https://other.example/") is None
    later = sources.parse_iso(until)
    monkeypatch.setattr(sources, "now", lambda: later)
    assert sources.refused_until("https://shop.example/a") is None
