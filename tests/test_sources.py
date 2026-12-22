"""The source layer: one polite client, staged and checked downloads, status, back-off."""

import asyncio
import json
import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from src.services import sources
from src.services.sources import Checked, Response, SourceClient, SourceError, SourceStore, UpdateSettings

URL = "https://db.ygoprodeck.com/api/v7/cardinfo.php"


def settings(config=None):
    import threading

    manager = SimpleNamespace(config=config if config is not None else {}, _lock=threading.RLock(), saved=0)
    manager.save_config = lambda: setattr(manager, "saved", manager.saved + 1)
    return UpdateSettings(manager)


class Web:
    """Answers requests from a list and remembers them."""

    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    async def __call__(self, url, params, headers):
        self.calls.append((url, params, dict(headers)))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def ok(value, **headers):
    return Response(200, headers, json.dumps(value).encode())


@pytest.fixture
def make(tmp_path):
    clock = SimpleNamespace(now=datetime(2026, 12, 22, 8, tzinfo=timezone.utc))
    slept = []

    async def sleep(seconds):
        slept.append(seconds)

    def build(*answers, config=None):
        client = SourceClient(SourceStore(str(tmp_path)), settings(config), Web(*answers), sleep, lambda: clock.now)
        client.slept, client.time = slept, clock
        return client

    return build


def count(value):
    return Checked(len(value))


async def fetch(client, name="cards"):
    value = await client.download(name, URL, check=count)
    if value is not None:
        await client.keep(name)
    return value


def test_the_user_agent_names_the_app_and_its_repository(make):
    client = make(ok([1]), ok([1]))
    asyncio.run(client.json(URL))
    agent = client.transport.calls[0][2]["User-Agent"]
    assert agent.startswith("OpenYuGi/") and sources.DEFAULT_CONTACT in agent and "Mozilla" not in agent
    client.settings.update(contact="https://example.test/me")
    asyncio.run(client.json(URL))
    assert "https://example.test/me" in client.transport.calls[1][2]["User-Agent"]


@pytest.mark.parametrize("url", ["http://db.ygoprodeck.com/x", "https://example.test/x",
                                 "https://db.ygoprodeck.com.example.test/x"])
def test_only_known_addresses_are_asked(make, url):
    client = make()
    with pytest.raises(ValueError):
        asyncio.run(client.get(url))
    assert client.transport.calls == []


def test_requests_to_one_source_keep_their_pause(make):
    client = make(ok([1]), ok([1]))

    async def two():
        await client.json(URL)
        await client.json(URL)

    asyncio.run(two())
    assert len(client.slept) == 1 and 0 < client.slept[0] <= sources.SOURCES["ygoprodeck"].pause


@pytest.mark.parametrize("answer, seconds", [
    (Response(403, {}, b""), 24 * 3600), (Response(401, {}, b""), 24 * 3600),
    (Response(429, {"Retry-After": "7200"}, b""), 7200), (Response(503, {}, b""), 900),
    (Response(429, {"retry-after": "9999999"}, b""), 24 * 3600), (Response(302, {"Location": "/x"}, b""), 900),
    (Response(429, {"Retry-After": "Tue, 22 Dec 2026 11:00:00 GMT"}, b""), 3 * 3600),
    (Response(200, {}, b'{"error":{"code":"maxlag"}}'), 900), (OSError("down"), 900), (ok([]), 900),
    (Response(200, {}, b"<html>"), 900),
])
def test_a_failure_stops_the_source_for_a_while_and_keeps_the_old_data(make, answer, seconds):
    client = make(ok([1, 2, 3]), answer, ok([1, 2, 3, 4]))
    asyncio.run(fetch(client))
    with pytest.raises(SourceError) as exc:
        asyncio.run(fetch(client))
    assert exc.value.retry_at == client.time.now + timedelta(seconds=seconds)
    assert client.store.read("cards") == [1, 2, 3]
    with pytest.raises(SourceError, match="waiting"):
        asyncio.run(fetch(client))
    assert len(client.transport.calls) == 2  # it was not asked again
    client.time.now += timedelta(seconds=seconds + 1)
    assert asyncio.run(fetch(client)) == [1, 2, 3, 4] == client.store.read("cards")
    status = client.store.status()["ygoprodeck"]
    assert status["failures"] == 0 and "last_error" not in status and "not_before" not in status


def test_repeated_failures_wait_longer_up_to_six_hours(make):
    client = make(*[Response(500, {}, b"")] * 9)
    waits = []
    for _ in range(9):
        with pytest.raises(SourceError) as exc:
            asyncio.run(client.get(URL))
        waits.append((exc.value.retry_at - client.time.now).total_seconds())
        client.time.now = exc.value.retry_at + timedelta(seconds=1)
    assert waits[:3] == [900, 1800, 3600] and waits[-1] == 6 * 3600


def test_a_download_that_shrinks_is_refused(make):
    client = make(ok(list(range(100))), ok(list(range(94))), ok(list(range(96))))
    asyncio.run(fetch(client))
    with pytest.raises(SourceError, match="only 94 entries"):
        asyncio.run(fetch(client))
    assert len(client.store.read("cards")) == 100
    client.time.now += timedelta(days=1)
    assert len(asyncio.run(fetch(client))) == 96


def test_unchanged_downloads_are_asked_for_conditionally(make):
    client = make(ok([1], ETag='"a"', **{"Last-Modified": "Mon"}), Response(304, {}, b""))
    asyncio.run(fetch(client))
    assert asyncio.run(fetch(client)) is None
    assert client.transport.calls[1][2]["If-None-Match"] == '"a"' and client.store.read("cards") == [1]


def test_a_download_is_only_kept_after_it_was_used(make):
    client = make(ok([1], ETag='"a"'))
    asyncio.run(client.download("cards", URL, check=count))
    assert client.store.read("cards") is None and "documents" not in client.store.status().get("ygoprodeck", {})


def test_a_download_that_was_not_used_is_not_fetched_again_for_a_while(make):
    client = make(ok([1], ETag='"a"'), ok([1, 2]))
    asyncio.run(client.download("cards", URL, check=count))
    assert asyncio.run(client.download("cards", URL, check=count)) == [1] and len(client.transport.calls) == 1
    client.time.now += timedelta(hours=13)
    assert asyncio.run(client.download("cards", URL, check=count)) == [1, 2]
    asyncio.run(client.keep("cards"))
    assert client.store.read("cards") == [1, 2] and not client.store.status()["ygoprodeck"]["held"]


@pytest.mark.parametrize("text", ["2026-12-21T02:47:02+0100", "2026-12-21T02:47:02.5+01:00", "2026-12-21T01:47:02Z",
                                  "2026-12-21T01:47:02.1234567+0000", "2026-12-21 01:47:02"])
def test_times_are_read_as_python_310_does(monkeypatch, text):
    class Strict(datetime):
        """``fromisoformat`` before Python 3.11: no "Z", a colon in the offset, 3 or 6 decimals."""

        @classmethod
        def fromisoformat(cls, value):
            if not re.fullmatch(r"\d{4}-\d\d-\d\d([T ]\d\d:\d\d(:\d\d(\.(\d{3}|\d{6}))?)?([+-]\d\d:\d\d)?)?", value):
                raise ValueError(value)
            return datetime.fromisoformat(value)

    monkeypatch.setattr(sources, "datetime", Strict)
    found = sources.parse_iso(text)
    assert found and found.astimezone(timezone.utc).replace(microsecond=0) == datetime(2026, 12, 21, 1, 47, 2, tzinfo=timezone.utc)
    assert sources.parse_iso("2026-12-2100") is None and sources.parse_iso(None) is None


def test_a_source_that_is_off_is_never_asked(make):
    client = make(config={"updates": {"sources": {"ygoprodeck": False}}})
    with pytest.raises(SourceError, match="switched off"):
        asyncio.run(client.get(URL))
    assert client.transport.calls == []


def test_settings_defaults_changes_and_damage():
    values = settings()
    assert values.get()["enabled"] and all(values.get()["sources"].values())
    changed = values.update(enabled=False, sources={"konami": False})
    assert not changed["enabled"] and not changed["sources"]["konami"] and changed["sources"]["yugipedia"]
    assert values.manager.saved == 1
    for bad in ({"sources": {"nope": True}}, {"contact": "a\r\nX: y"}):
        with pytest.raises(ValueError):
            values.update(**bad)
    assert settings({"updates": "broken"}).get()["enabled"]
    assert settings({"updates": {"sources": [], "contact": 5}}).get()["contact"] == sources.DEFAULT_CONTACT


def test_damaged_files_are_treated_as_missing(tmp_path):
    store = SourceStore(str(tmp_path))
    store.write("cards", b"[1]")
    (tmp_path / "cards.json.gz").write_bytes(b"\x1f\x8bbroken")
    (tmp_path / "status.json").write_text("{")
    assert store.read("cards") is None and store.status() == {}


def test_every_fetch_is_logged_without_its_parameters(tmp_path, caplog):
    async def transport(url, params, headers):
        return ok([1])

    client = SourceClient(SourceStore(str(tmp_path)), settings(), transport)
    with caplog.at_level("INFO"):
        asyncio.run(client.json("https://db.ygoprodeck.com/api/v7/cardinfo.php", {"name": "Secret Card"}))
    assert "ygoprodeck: /api/v7/cardinfo.php (HTTP 200" in caplog.text and "Secret" not in caplog.text
