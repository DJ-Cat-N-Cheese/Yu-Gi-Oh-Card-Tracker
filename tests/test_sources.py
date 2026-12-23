"""The source layer: one polite client, staged and checked downloads, status, back-off."""

import asyncio
import io
import json
import re
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
import requests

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
    (Response(403, {}, b""), 900), (Response(401, {}, b""), 900),
    (Response(403, {}, b'{"error":{"code":"blocked","info":"You have been blocked"}}'), 900),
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


def test_a_refusal_is_asked_again_after_15_minutes_an_hour_and_then_once_a_day(make):
    client = make(*[Response(403, {}, b"")] * 4, ok([1]), Response(403, {}, b""))
    waits = []
    for _ in range(4):
        with pytest.raises(SourceError) as exc:
            asyncio.run(client.get(URL))
        waits.append((exc.value.retry_at - client.time.now).total_seconds())
        client.time.now = exc.value.retry_at + timedelta(seconds=1)
    assert waits == [900, 3600, 24 * 3600, 24 * 3600]
    asyncio.run(fetch(client))
    with pytest.raises(SourceError) as exc:  # an answer in between begins from the start
        asyncio.run(client.get(URL))
    assert exc.value.retry_at == client.time.now + timedelta(seconds=900)


# As Yugipedia answers since December 2026.
THUMBSIZE = (b'{"error":{"code":"thumbsize-blocked","info":"Outside yugipedia.com pages, the API does not create thumbnails '
             b'(iiurlwidth, iiurlheight, pithumbsize). Request the original image URL instead (iiprop=url without a size)."}}')


def test_a_question_that_nobody_gets_an_answer_to_stops_nothing_else(make):
    client = make(Response(403, {}, THUMBSIZE), ok([1]))
    with pytest.raises(SourceError, match="thumbsize-blocked.*original image") as exc:
        asyncio.run(client.get(URL))
    assert exc.value.retry_at is None and "not_before" not in client.store.status().get("ygoprodeck", {})
    assert asyncio.run(client.json(URL)) == [1]


BLOCKS = ["blocked", "autoblocked", "globalblocking-ipblocked", "globalblocking-ipblocked-range", "systemblocked", "torblocked", "ip-blocked",
          "useragent-blocked", "bot-blocked", "forbidden", "unauthorized", "throttled", "readapidenied", "ratelimited"]


def error(code):
    return json.dumps({"error": {"code": code, "info": "x"}}).encode()


@pytest.mark.parametrize("body", [b"", b"<html>Forbidden", b"{", b"[1]", b'{"error":"no"}', *map(error, [*BLOCKS, "login-required", "something-new"])])
def test_a_refusal_that_may_mean_the_app_is_one(make, body):
    client = make(Response(403, {}, body))
    with pytest.raises(SourceError, match="refused") as exc:
        asyncio.run(client.get(URL))
    assert exc.value.retry_at == client.time.now + timedelta(minutes=15)


@pytest.mark.parametrize("body", [b"", *map(error, [*BLOCKS, "something-new"])])
def test_a_refusal_by_hand_that_may_mean_the_app_is_one(asked_by_hand, body):
    asked_by_hand[0].append((403, body))
    sources.fetch(URL)
    assert SourceStore().status()["ygoprodeck"]["refusals"] == 1


@pytest.mark.parametrize("code", BLOCKS)
def test_a_block_that_comes_with_status_200_is_one(make, asked_by_hand, code):
    with pytest.raises(SourceError, match="refused"):
        asyncio.run(make(Response(200, {}, error(code))).get(URL))
    asked_by_hand[0].extend([(403, b""), (200, error(code))])
    sources.fetch(URL, early=True)
    waits = SourceStore().status()["ygoprodeck"]["not_before"]
    sources.fetch(URL, early=True)
    assert SourceStore().status()["ygoprodeck"]["not_before"] == waits  # it is no success either


def test_questions_that_were_on_their_way_together_count_as_one_refusal(make):
    client = make()
    untils = [client.note_failure("ygoprodeck", f"{sources.REFUSED} (HTTP 403)", refused=True) for _ in range(3)]
    assert set(untils) == {client.time.now + timedelta(minutes=15)} and client.store.status()["ygoprodeck"]["refusals"] == 1


@pytest.mark.parametrize("answer", [(503, b""), (429, b""), (404, b""), (400, b"{}"), (302, b""), (200, b'{"error":{"code":"maxlag"}}')])
def test_nothing_but_a_real_answer_ends_or_shortens_the_wait(asked_by_hand, monkeypatch, answer):
    answers, _ = asked_by_hand
    client = SourceClient()
    with client.store.edit_status("ygoprodeck") as entry:
        entry.update(refusals=2)
    until = client.note_failure("ygoprodeck", f"{sources.REFUSED} (HTTP 403)", refused=True)
    answers.append(answer)
    assert sources.fetch(URL, early=True).status_code == answer[0]
    status = SourceStore().status()["ygoprodeck"]
    assert sources.parse_iso(status["not_before"]) >= until.replace(microsecond=0) and status["refusals"] == 3
    with pytest.raises(SourceError, match="waiting"):  # and it was the only early question
        sources.fetch(URL, early=True)


def test_an_answer_that_was_on_its_way_before_a_refusal_does_not_end_the_wait(asked_by_hand):
    client = SourceClient()
    with client.store.edit_status("ygoprodeck") as entry:
        entry.update(refusals=1, not_before="2020-01-01T00:00:00+00:00")
    client.note_failure("ygoprodeck", f"{sources.REFUSED} (HTTP 403)", refused=True)
    client.answers_again("ygoprodeck", "2020-01-01T00:00:00+00:00")
    assert client.blocked_until("ygoprodeck")


@pytest.fixture
def asked_by_hand(tmp_path, monkeypatch):
    """``fetch``, with the answers in order: ``(status, body)``."""
    monkeypatch.setattr(sources, "SOURCES_DIR", str(tmp_path))
    monkeypatch.setattr(sources.time, "sleep", lambda _seconds: None)
    answers, asked = [], []

    def get(url, params=None, headers=None, timeout=None, stream=False):
        asked.append(url)
        status, body = answers.pop(0)
        response = requests.Response()
        response.status_code, response.raw = status, io.BytesIO(body)
        return response

    monkeypatch.setattr(requests, "get", get)
    return answers, asked


def test_a_person_may_ask_once_while_a_source_waits_after_a_refusal(asked_by_hand):
    answers, asked = asked_by_hand
    answers += [(403, b""), (403, b"")]
    assert sources.fetch(URL, early=True).status_code == sources.fetch(URL, early=True).status_code == 403
    for _ in range(2):
        with pytest.raises(SourceError, match="waiting"):
            sources.fetch(URL, early=True)
    assert len(asked) == 2
    status = SourceStore().status()["ygoprodeck"]
    assert status["refusals"] == 1  # what a person tries does not make the wait longer


def test_what_runs_by_itself_leaves_the_early_question_to_a_person(asked_by_hand):
    answers, asked = asked_by_hand
    answers += [(403, b""), (200, b"[1]")]
    sources.fetch(URL)
    for _ in range(2):
        with pytest.raises(SourceError, match="waiting"):
            sources.fetch(URL)
    assert sources.fetch(URL, early=True).status_code == 200 and len(asked) == 2


def test_what_a_person_asks_for_by_a_button_or_a_link_may_ask_early_and_nothing_else(asked_by_hand, monkeypatch):
    from src.api import routes_catalog, routes_db
    from src.services.ygo_api import ygo_service
    from src.services.yugipedia_service import yugipedia_service

    answers, asked = asked_by_hand
    monkeypatch.setattr(ygo_service, "_overlay_to_read", lambda: None)
    refresh = lambda: routes_catalog.refresh_database(routes_catalog.RefreshRequest())  # noqa: E731
    links = [lambda: routes_db._page_of_card("https://yugipedia.com/wiki/A"), lambda: routes_db._page_of_set("https://yugipedia.com/wiki/A")]
    others = [lambda: ygo_service.fetch_card_database("en"), lambda: yugipedia_service.get_all_decks(), lambda: yugipedia_service.get_card_data_by_name("A")]

    def ask(question):
        asked.clear()
        answers[:] = [(503, b"")] * 9
        try:
            asyncio.run(question())
        except Exception:  # each says in its own way that there is no answer
            pass
        return len(asked)

    for person in (refresh, *links):
        for source in ("ygoprodeck", "yugipedia"):
            with SourceStore().edit_status(source) as entry:
                entry.clear()
            SourceClient().note_failure(source, f"{sources.REFUSED} (HTTP 403)", refused=True)
        assert [ask(other) for other in others] == [0, 0, 0]
        assert [ask(person) for _ in range(2)] == [1, 0]


def test_a_source_that_answers_a_person_again_is_asked_as_before(asked_by_hand):
    answers, asked = asked_by_hand
    answers += [(403, b""), (200, b"[1]"), (200, b"[1]")]
    assert [sources.fetch(URL, early=True).status_code for _ in range(3)] == [403, 200, 200]
    assert not {"not_before", "refusals", "last_error", "asked_in"} & set(SourceStore().status()["ygoprodeck"])


def test_a_question_by_hand_that_nobody_gets_an_answer_to_stops_nothing_else(asked_by_hand):
    answers, asked = asked_by_hand
    answers += [(403, THUMBSIZE)] * 2 + [(200, b"[1]")]
    assert [sources.fetch(URL, early=True).status_code for _ in range(3)] == [403, 403, 200]


def test_a_too_large_answer_is_not_read(asked_by_hand):
    answers, asked = asked_by_hand
    answers += [(200, b"x" * 300_000), (200, b"x" * 1000)]
    assert sources.fetch(URL, most=100_000).content == b"" and len(sources.fetch(URL, most=1000).content) == 1000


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
