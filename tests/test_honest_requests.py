"""No request pretends to be a browser, and a site that refuses the app is left alone."""

import asyncio
import re
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

from src.services import deck_import_service as decks
from src.services import local_model, sources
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
    for path in (REPO / "src" / "services").glob("*.py"):
        if path.name not in ("sources.py", "local_model.py"):  # the second look: see the next test
            assert not re.search(r"requests\.(get|post|head|Session)\b", re.sub(r"#.*", "", path.read_text())), path.name


def test_the_second_look_downloads_only_these_files_and_says_who_asks():
    """It asks by itself, because a broken download of this size has to go on where it was. So all it may ask for stands here
    once more: whoever changes an address or a checksum has to change it in both places."""
    llama = "https://github.com/ggml-org/llama.cpp/releases/download/b13368/llama-b13368-bin-"
    qwen = "https://huggingface.co/Qwen/Qwen3-VL-2B-Instruct-GGUF/resolve/52d6c8ffea26cc873ac5ad116f8631268d7eb503/"
    assert {one.url: one.sha256 for one in (local_model.MODEL, local_model.EYES, *local_model.PROGRAMS.values())} == {
        qwen + "Qwen3VL-2B-Instruct-Q4_K_M.gguf": "089d75c52f4b7ffc56ba998ffc50aae89fcafc755f9e7208aacca281dca6c2ae",
        qwen + "mmproj-Qwen3VL-2B-Instruct-Q8_0.gguf": "f9a68fabba69c3b81e153367b2c7521030b0fa8bb0de400c9599c8e6725f9c82",
        llama + "macos-arm64.tar.gz": "615d610946ca893197d29d6fe4fced29db4a65aafc06c6883617902cdf8b066c",
        llama + "win-cpu-x64.zip": "6ddc1b22f4d41c191097cb1474e6ccc64d76f006c2b178cb04c61e64cddc103f",
        llama + "ubuntu-x64.tar.gz": "20bc773e5520fd593df1cd7f51d9845f4b7e565296fbda940db739727358ba83",
    }
    files = local_model.ModelFiles("anywhere")
    assert files.model == (local_model.MODEL, local_model.EYES) and files.program in (None, *local_model.PROGRAMS.values())
    code = (REPO / "src" / "services" / "local_model.py").read_text()
    assert set(re.findall(r"https?://[^\s\"']+", code)) == {llama, qwen}
    # Whatever else of the library it would call, ``patch`` and ``delete`` too, shows here.
    assert sorted(re.findall(r"\brequests\.\w+[(\w.]*", code)) == ["requests.RequestException", "requests.get(wanted.url"]
    assert "from requests" not in code
    assert '"User-Agent": "OpenYuGi"' in code


@pytest.mark.parametrize("error,said", [
    (requests.ConnectionError("HTTPSConnectionPool(host='a')"), "No answer"), (TimeoutError(), "No answer"),
    (OSError(28, "No space left on device"), "No space left on device"), (KeyError(), "KeyError"), (ValueError("only 3 entries"), "only 3 entries")])
def test_a_failure_is_said_without_the_words_of_the_program(error, said):
    assert sources.reason(error) == said
