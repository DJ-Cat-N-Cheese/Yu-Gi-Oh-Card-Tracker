"""No request pretends to be a browser, and a site that refuses the app is left alone."""

import asyncio
import re
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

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


def test_konami_is_not_asked_while_it_is_switched_off(monkeypatch, tmp_path):
    calls = []

    def get(url, headers=None, timeout=None):
        calls.append(url)
        key = "ban_" + url.split("=")[-1]
        return SimpleNamespace(status_code=200, headers={}, text="", json=lambda: {"data": [{"id": 1, "banlist_info": {key: "Banned"}}]})

    monkeypatch.setattr(bans, "requests", SimpleNamespace(get=get, head=get))
    monkeypatch.setattr(bans, "BANLIST_DIR", str(tmp_path / "bans"))
    monkeypatch.setattr(bans, "source_enabled", lambda source: source != "konami")
    service = bans.BanlistService()
    asyncio.run(service.fetch_default_banlists())
    assert calls and not any("yugioh-card.com" in u for u in calls)
    assert len(service.problems) == 1 and "switched off" in service.problems[0]


def test_an_old_refusal_is_forgotten(monkeypatch):
    until = sources.remember_refusal("https://shop.example/a", 403)
    assert sources.refused_until("https://shop.example/b") == until
    assert sources.refused_until("https://other.example/") is None
    later = sources.parse_iso(until)
    monkeypatch.setattr(sources, "now", lambda: later)
    assert sources.refused_until("https://shop.example/a") is None


def _answers(monkeypatch, status=200):
    seen = []

    def get(url, params=None, headers=None, timeout=None):
        seen.append((time.monotonic(), url, headers))
        return SimpleNamespace(status_code=status, json=lambda: {"data": [], "query": {}})

    monkeypatch.setattr("requests.get", get)
    return seen


def test_every_request_to_a_source_has_one_name_and_one_spacing(monkeypatch, real_spacing):
    from src.services.ygo_api import SETS_API_URL
    from src.services.yugipedia_service import YugipediaService

    seen, waits = _answers(monkeypatch), []
    spacing = sources.Spacing()
    monkeypatch.setattr(sources, "SPACING", spacing)
    monkeypatch.setattr(sources, "time", SimpleNamespace(monotonic=lambda: 100.0, sleep=waits.append))  # the clock stands still
    asyncio.run(YugipediaService().get_all_decks())  # three at the same time
    pause = sources.SOURCES["yugipedia"].pause
    assert [round(w, 3) for w in sorted(waits)] == [0, pause, 2 * pause]
    assert sources.SourceClient()._spacing.wait(sources.SOURCES["yugipedia"]) == pytest.approx(3 * pause)  # the daily job waits too
    sources.fetch(SETS_API_URL)
    assert waits[-1] == 0 and len(seen) == 4  # another source, its own turn
    assert {headers["User-Agent"] for *_, headers in seen} == {sources.app_user_agent()}


def test_a_source_that_refuses_is_left_alone_by_every_part_of_the_app(monkeypatch):
    seen = _answers(monkeypatch, 403)
    assert sources.fetch("https://yugipedia.com/api.php").status_code == 403
    with pytest.raises(sources.SourceError, match="waiting after"):
        sources.fetch("https://yugipedia.com/api.php")
    with pytest.raises(sources.SourceError, match="waiting after"):
        asyncio.run(sources.SourceClient().get("https://yugipedia.com/api.php"))
    assert len(seen) == 1


def test_having_been_offline_does_not_stop_a_person_from_trying_again(monkeypatch):
    sources.SourceClient().note_failure("yugipedia", "no answer (ClientConnectorError)")
    _answers(monkeypatch)
    assert sources.fetch("https://yugipedia.com/api.php").status_code == 200


def test_no_other_module_asks_a_source_directly():
    allowed = {"sources.py", "banlist_service.py"}  # the ban lists use the same name and leave a refusal alone
    for path in (REPO / "src" / "services").glob("*.py"):
        if path.name not in allowed:
            assert not re.search(r"requests\.(get|post|head|Session)\b", re.sub(r"#.*", "", path.read_text())), path.name


def test_ban_lists_are_a_weekly_job_that_says_what_was_not_read(monkeypatch, tmp_path):
    offline = []

    def get(url, headers=None, timeout=None):
        if offline:
            raise requests.ConnectionError(f"HTTPSConnectionPool(host='{url}')")
        if "yugioh-card.com" in url:
            return SimpleNamespace(status_code=200, headers={}, text="list_2026-11-01")
        key = "ban_" + url.split("=")[-1]
        return SimpleNamespace(status_code=200, headers={}, json=lambda: {"data": [{"id": 1, "banlist_info": {key: "Banned"}}]})

    monkeypatch.setattr(bans, "requests", SimpleNamespace(get=get, head=get))
    monkeypatch.setattr(bans, "BANLIST_DIR", str(tmp_path / "bans"))
    service = bans.BanlistService()
    job, = service.jobs()
    assert asyncio.run(job.run(lambda _: None))["TCG"] == "2026-11-01" and job.every.days == 7
    offline.append(1)
    with pytest.raises(sources.SourceError) as failed:
        asyncio.run(job.run(lambda _: None))
    assert str(failed.value) == "Ban lists: TCG: No answer; OCG: No answer; Goat: No answer; Genesys: No answer"


@pytest.mark.parametrize("error,said", [
    (requests.ConnectionError("HTTPSConnectionPool(host='a')"), "No answer"), (TimeoutError(), "No answer"),
    (OSError(28, "No space left on device"), "No space left on device"), (KeyError(), "KeyError"), (ValueError("only 3 entries"), "only 3 entries")])
def test_a_failure_is_said_without_the_words_of_the_program(error, said):
    assert sources.reason(error) == said
