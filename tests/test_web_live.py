"""The live channel: who may listen, what arrives, and that nobody misses anything."""

import asyncio
import json
import threading
import time

import pytest
from starlette.websockets import WebSocketDisconnect

from src.api import routes_live
from src.core import live as core_live
from src.core.audit import audit
from src.web import live
from tests.web_helpers import WEB, server  # noqa: F401  (fixture)

OWN = {"origin": "http://testserver"}
LIVE = "/api/v1/live"


@pytest.fixture
def channel(monkeypatch):
    channel = live.Channel(server_id="here", keep=5)
    monkeypatch.setattr(live, "channel", channel)
    channel.start()
    yield channel
    channel.stop()


def _position(client):
    return client.get("/api/v1/session").json()["live"]


def test_who_is_new_hears_what_was_saved_since_the_session_was_asked(server, channel):
    client = server.browser()
    position = _position(client)
    core_live.publish("collection:Main.json", "changed", {"revision": "2"})  # before the channel is open
    core_live.publish("jobs", "changed", {})
    with client.websocket_connect(LIVE, headers=OWN) as socket:
        socket.send_json({"subscribe": ["collection"], "resume": position})
        assert socket.receive_json() == {"seq": 0, "topic": "live", "type": "ready", "data": {"server_id": "here"}}
        assert socket.receive_json() == {"seq": 1, "topic": "collection:Main.json", "type": "changed", "data": {"revision": "2"}}
        core_live.publish("collection:Other.json", "removed", {"file": "Other.json"})  # while it is open
        assert socket.receive_json()["seq"] == 3
        socket.send_json({"subscribe": ["jobs"]})
        time.sleep(0.2)
        core_live.publish("collection:Main.json", "changed", {})
        core_live.publish("jobs", "changed", {"id": "a"})
        assert socket.receive_json()["seq"] == 5


@pytest.mark.parametrize("resume", [{"server_id": "another", "seq": 0}, {"server_id": "here", "seq": 1},
                                    {"server_id": "here", "seq": 99}])
def test_whoever_missed_too_much_is_told_to_load_again(server, channel, resume):
    client = server.browser()
    for _ in range(9):  # five are kept
        core_live.publish("jobs", "changed", {})
    with client.websocket_connect(LIVE, headers=OWN) as socket:
        socket.send_json({"subscribe": ["jobs"], "resume": resume})
        hello = socket.receive_json()
        assert (hello["type"], hello["seq"]) == ("resync", 9)
        core_live.publish("jobs", "changed", {})
        assert socket.receive_json()["seq"] == 10
    answer = client.get(f"{LIVE}/poll", params={"after": resume["seq"], "server_id": resume["server_id"], "topics": "jobs"})
    assert answer.json() == {"server_id": "here", "seq": 10, "resync": True, "events": []}


def test_a_history_entry_names_its_area_and_many_are_one_event(server, channel, monkeypatch):
    monkeypatch.setattr(live, "CHANGES_WAIT_SECONDS", 2)  # a busy machine may need longer than usual for the 51 entries
    client = server.browser()
    with client.websocket_connect(LIVE, headers=OWN) as socket:
        socket.send_json({"subscribe": ["changes"]})
        socket.receive_json()
        with audit.batch("Many"):
            for number in range(50):
                audit.record("deck", f"main/{number}.ydk", "create")
            audit.record("something_new", "1", "create")
        event = socket.receive_json()
    assert event["data"] == {"areas": ["decks", "history"]}
    assert channel.position == 1


def test_signing_out_closes_the_channel_at_once(server, channel):
    client = server.browser()
    with client.websocket_connect(LIVE, headers=OWN) as socket:
        socket.send_json({"subscribe": ["jobs"]})
        socket.receive_json()
        assert client.delete("/api/v1/session", headers=WEB).status_code == 200
        with pytest.raises(WebSocketDisconnect) as closed:
            socket.receive_json()
    assert closed.value.code == 1008


def test_a_revoked_key_hears_nothing_more(server, channel):
    stranger = server.browser(signed_in=False)
    created = server.keys.create_key("reader", "read")
    headers = {"Authorization": f"Bearer {created.key}"}
    with stranger.websocket_connect(LIVE, headers=headers) as socket:
        socket.send_json({"subscribe": ["jobs"]})
        assert socket.receive_json()["type"] == "ready"
        server.keys.revoke_key(created.record.id)
        core_live.publish("jobs", "changed", {"secret": True})
        with pytest.raises(WebSocketDisconnect) as closed:
            socket.receive_json()
    assert closed.value.code == 1008


@pytest.mark.parametrize("text", ["", "[]", "{}", '{"subscribe": []}', '{"subscribe": ["a"], "more": 1}',
                                  json.dumps({"subscribe": ["a"] * 21}), json.dumps({"subscribe": ["a" * 301]}),
                                  json.dumps({"subscribe": ["a"], "x": "y" * 20_000})])
def test_a_message_that_makes_no_sense_ends_the_channel(server, channel, text):
    with server.browser().websocket_connect(LIVE, headers=OWN) as socket:
        socket.send_text(text)
        with pytest.raises(WebSocketDisconnect) as closed:
            socket.receive_json()
    assert closed.value.code == 1003


def test_silence_and_too_many_channels_are_refused(server, channel, monkeypatch):
    client = server.browser()
    monkeypatch.setattr(routes_live, "HELLO_SECONDS", 0.05)
    with client.websocket_connect(LIVE, headers=OWN) as socket, pytest.raises(WebSocketDisconnect):
        socket.receive_json()
    monkeypatch.setattr(routes_live, "MAX_CHANNELS", 0)
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(LIVE, headers=OWN):
            pass
    assert routes_live._open_channels == 0


def test_a_quiet_channel_shows_that_it_lives(server, channel, monkeypatch):
    monkeypatch.setattr(routes_live, "BEAT_SECONDS", 0.05)
    with server.browser().websocket_connect(LIVE, headers=OWN) as socket:
        socket.send_json({"subscribe": ["jobs"]})
        assert [socket.receive_json()["type"] for _ in range(3)] == ["ready", "beat", "beat"]


# --------------------------------------------------------------------------- waiting requests


def _poll(client, after, topics="jobs", **options):
    return client.get(f"{LIVE}/poll", params={"after": after, "server_id": "here", "topics": topics}, **options)


def test_a_waiting_request_answers_with_the_first_event(server, channel, monkeypatch):
    client = server.browser()
    threading.Timer(0.2, core_live.publish, ("scan", "changed", {})).start()  # not for this one
    threading.Timer(0.4, core_live.publish, ("jobs", "changed", {"id": "a"})).start()
    answer = _poll(client, 0).json()
    assert (answer["seq"], answer["resync"]) == (2, False)
    assert answer["events"] == [{"seq": 2, "topic": "jobs", "type": "changed", "data": {"id": "a"}}]
    monkeypatch.setattr(routes_live, "POLL_SECONDS", 0.05)
    assert _poll(client, 2).json() == {"server_id": "here", "seq": 2, "resync": False, "events": []}


def test_a_waiting_request_ends_with_its_session_and_with_the_server(server, channel):
    client = server.browser()
    session = client.cookies
    threading.Timer(0.3, lambda: (server.store.end_all(), channel.wake())).start()
    assert _poll(client, 0).status_code == 401
    assert session is not None and server.browser(signed_in=False).get(f"{LIVE}/poll").status_code == 401
    threading.Timer(0.3, channel.stop).start()
    began = time.monotonic()
    assert _poll(server.browser(), channel.position).status_code == 200
    assert time.monotonic() - began < 5


def test_events_from_many_threads_arrive_once_and_in_order():
    channel = live.Channel(server_id="here", keep=5000)

    async def read():
        got, after = [], 0
        while len(got) < 2000:
            await channel.wait(after, 5)
            events, after = channel.read(after, ["jobs"])
            got += [event.seq for event in events]
        return got

    threads = [threading.Thread(target=lambda: [channel.publish("jobs", "x", None) for _ in range(500)]) for _ in range(4)]
    for thread in threads:
        thread.start()
    assert asyncio.run(read()) == list(range(1, 2001))
