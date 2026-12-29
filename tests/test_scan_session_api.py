"""The routes of the scan session and of Review: shapes, refusals, who may do what."""

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from starlette.requests import Request

from src.api import common
from src.api.errors import ApiError
from src.api.routes_scan_session import send_capture
from src.core.models import Collection
from src.core import persistence
from src.core.persistence import PersistenceManager
from src.services import operations as operations_module
from src.services import scanning
from src.services.card_scans import CardScans
from src.services.review_desk import ReviewDesk
from src.services.review_queue import ReviewQueueService
from src.services.scan_saving import ScanSaver
from src.services.ygo_api import ygo_service
from tests.scan_helpers import EngineError, Scanner, catalog, jpeg, seen, shows, value
from tests.scan_saving_helpers import operations_for
from tests.web_helpers import WEB, server  # noqa: F401

API = "/api/v1"


@pytest.fixture
def app(server, tmp_path, monkeypatch):  # noqa: F811
    async def cards():
        return catalog()["en"]

    scanner = Scanner(tmp_path)
    store = PersistenceManager(data_dir=str(tmp_path / "collections"))
    store.save_collection(Collection(name="Main", cards=[]), "main.json")
    monkeypatch.setattr(persistence, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(common, "card_database", cards)
    monkeypatch.setattr(scanning, "scan_session", scanner.session)
    monkeypatch.setattr(scanning, "review_desk", scanner.desk)
    monkeypatch.setattr(scanning, "scan_saver", ScanSaver(scanner.session, operations_for(tmp_path, store, monkeypatch), object(), str(tmp_path / "raw")))
    server.scanner, server.client, server.collections = scanner, server.browser(), store
    server.client.headers.update(WEB)
    return server


def now(app, *item_ids):
    """The cards as a page that is up to date has seen them."""
    return [{"id": i, "revision": app.scanner.session.item(i).revision} for i in item_ids]


def send(client, picture=None, name="p1", **meta):
    return client.post(f"{API}/scan/captures", files={"frame": ("f.jpg", picture or jpeg(), "image/jpeg")},
                       data={"meta": json.dumps({"capture_id": name, "device_id": "phone", **meta})})


def test_from_picture_to_collection(app):
    app.scanner.engine.answers = [shows(seen("a")), shows(seen("b", reason="rarity", rarity=value(None, options=("Common",))))]
    answer = send(app.client, placement="1", covered=0.4, at=1.5)
    assert (answer.status_code, answer.json()) == (202, {"accepted": True, "reason": None, "queue": 1, "item_id": None})
    send(app.client, name="p2")
    app.scanner.work()
    meta = app.scanner.engine.metas[0]
    assert (meta.device, meta.placement, meta.covered, meta.at) == ("phone", "1", 0.4, 1.5)
    assert app.client.get(f"{API}/scan/captures/p1").json()["item_id"] == "a"
    session = app.client.patch(f"{API}/scan/session?device_id=phone", json={"collection": "main.json"}).json()
    assert (session["counts"]["ready"], session["counts"]["needs_review"], session["camera"]["this_device"]) == (1, 1, True)

    details = app.client.get(f"{API}/review/items/b").json()
    assert details["asks"]["field"] == "rarity" and "rarity" in details["open"]
    refusal = app.client.post(f"{API}/review/items/b/resolve", json={"revision": details["revision"]})
    assert (refusal.status_code, refusal.json()["code"], refusal.json()["field"]) == (422, "rarity_needed", "rarity")
    choice = next(c["id"] for c in details["choices"] if c["rarity"] == "Common")
    answered = app.client.post(f"{API}/review/items/b/resolve", json={"choice_id": choice, "revision": details["revision"]}).json()
    assert answered["where"] == "scan_session" and answered["items"][0]["state"] == "ready"

    saved = app.client.post(f"{API}/scan/session/commit", json={"items": now(app, "a", "b")}).json()
    assert (saved["cards"], saved["in_review"]) == (2, 0)
    assert sum(e.quantity for c in app.collections.load_collection("main.json").cards for v in c.variants for e in v.entries) == 2
    assert app.client.get(f"{API}/scan/items").json()["total"] == 0


def test_pictures_are_private(app):
    app.scanner.scan(shows(seen("a", reason="rarity")))
    item = app.client.get(f"{API}/review/items").json()["items"][0]
    for url in (item["frame_url"], item["card_url"], f"{API}/review/items/a/frame"):
        answer = app.client.get(url)
        assert (answer.status_code, answer.headers["cache-control"]) == (200, "private, no-store")
    assert app.browser(signed_in=False).get(item["frame_url"]).status_code == 401


@pytest.mark.parametrize("picture, meta, status, code", [
    (b"GIF89a....", {}, 415, "unsupported_media_type"), (b"\xff\xd8\xffnothing", {}, 422, "invalid_picture"),
    (None, {"covered": 2}, 422, "validation_failed"), (None, {"unknown": 1}, 422, "validation_failed"), (None, {"name": "../x"}, 422, "validation_failed")])
def test_bad_pictures_are_refused(app, picture, meta, status, code):
    answer = send(app.client, picture, **meta)
    assert (answer.status_code, answer.json()["code"]) == (status, code)
    assert not app.scanner.session.state.captures


def test_a_picture_brings_the_slot_its_page_showed(app):
    """An older page names none: then the next one counts, as before."""
    app.scanner.engine.answers = [shows(seen(name)) for name in "abc"]
    at = {"condition": "Near Mint", "storage": None}
    app.client.patch(f"{API}/scan/session", json={"auto_slot": {"enabled": True, "slot": 2}})
    app.client.patch(f"{API}/scan/session", json={"auto_slot": {"slot": 6}})
    for number, place in enumerate([{**at, "slot": {"page": 1, "slot": 2}}, at, {**at, "slot": None}]):
        assert send(app.client, name=f"p{number}", placement=f"{number}", began="laid", place=place).json()["accepted"]
    app.scanner.work()
    assert [app.scanner.session.item(name).position for name in "abc"] == ["P1-S2", "P1-S6", None]


def test_a_picture_may_say_how_long_it_waited(app):
    app.scanner.engine.answers = [shows(seen("a"))]
    assert send(app.client, placement="1", waited=3600).status_code == 202
    app.scanner.work()
    ago = datetime.now(timezone.utc) - datetime.fromisoformat(app.scanner.session.item("a").created_at.replace("Z", "+00:00"))
    assert 3599 < ago.total_seconds() < 3660


def test_unread_pictures_can_be_decided(app):
    app.scanner.engine.answers = [EngineError("timeout")] * 3
    send(app.client)
    app.scanner.work()
    (picture,) = app.client.get(f"{API}/scan/session").json()["pictures"]
    assert picture["state"] == "unread" and app.client.get(picture["picture_url"]).status_code == 200
    assert app.client.post(f"{API}/scan/captures/p1", json={"action": "ask"}).json()["state"] == "done"
    assert app.client.get(f"{API}/review/items").json()["pending"] == 1


def test_reading_can_wait_and_a_waiting_picture_can_go(app):
    app.scanner.engine.answers = [shows(seen("b"))]
    settings = app.client.patch(f"{API}/scan/session", json={"reading_paused": True, "result_ms": 0}).json()["settings"]
    assert (settings["reading_paused"], settings["paused"], settings["result_ms"]) == (True, False, 0)
    assert send(app.client).json()["accepted"] and send(app.client, name="p2").json()["accepted"]
    app.scanner.work()
    pictures = app.client.get(f"{API}/scan/session").json()["pictures"]
    assert [(p["capture_id"], p["state"]) for p in pictures] == [("p1", "waiting"), ("p2", "waiting")] and not app.scanner.engine.metas
    assert app.client.get(pictures[0]["picture_url"]).headers["content-type"] == "image/jpeg"
    assert app.client.post(f"{API}/scan/captures/p1", json={"action": "discard"}).status_code == 200
    app.client.patch(f"{API}/scan/session", json={"reading_paused": False})
    app.scanner.work()
    assert [i["id"] for i in app.client.get(f"{API}/scan/items").json()["items"]] == ["b"]
    assert app.client.patch(f"{API}/scan/session", json={"result_ms": 60_000}).status_code == 422


def test_the_text_reader_is_chosen_only_where_the_scanner_offers_it(app):
    engine, chosen = app.scanner.engine, []
    app.scanner.scan(shows(seen("a")))
    assert app.client.get(f"{API}/scan/session").json()["engine"]["readers"] == []
    engine.readers, engine.set_reader = lambda: ("accurate", "fast"), chosen.append
    assert app.client.get(f"{API}/scan/session").json()["engine"]["readers"] == ["accurate", "fast"]
    for reader in ("fast", "automatic"):
        assert app.client.patch(f"{API}/scan/session", json={"reader": reader}).json()["settings"]["reader"] == reader
        app.scanner.scan(shows(seen(reader)))
        app.scanner.scan(shows(seen(reader)))
    assert chosen == ["fast", None]

    def gone(name):
        chosen.append(name)
        if name:
            raise ValueError(name)

    engine.set_reader = gone
    app.client.patch(f"{API}/scan/session", json={"reader": "accurate"})
    app.scanner.scan(shows(seen("still-read", card_id=2)))
    assert chosen[-2:] == ["accurate", None] and app.scanner.session.item("still-read")
    assert app.client.patch(f"{API}/scan/session", json={"reader": "other"}).status_code == 422


def test_what_holds_for_all_cards_is_only_what_the_owner_says(app):
    url = f"{API}/scan/session"
    assert app.client.get(url).json()["settings"]["same_for_all"] == {"language": None, "first_edition": None, "mixed_editions": False}
    said = app.client.patch(url, json={"same_for_all": {"first_edition": True, "language": "de"}}).json()["settings"]["same_for_all"]
    assert said == {"language": "DE", "first_edition": True, "mixed_editions": False}
    off = app.client.patch(url, json={"same_for_all": {"first_edition": None}}).json()["settings"]["same_for_all"]
    assert off == {"language": "DE", "first_edition": None, "mixed_editions": False}
    assert app.client.patch(url, json={"same_for_all": {"rarity": "Common"}}).status_code == 422


def test_a_page_is_offered_only_its_own_steps_and_its_save_is_one_of_them(app):
    app.scanner.engine.answers = [shows(seen("a")), shows(seen("b", reason="edition", set_code=value("AAA-EN002"), card_id=2, image_id=2, rarity=value("Common"), first_edition=value(None))), shows(seen("c"))]
    for number in (1, 2):
        send(app.client, name=f"p{number}", device_id="desk")
    app.scanner.work()
    steps = lambda device: app.client.get(f"{API}/scan/session?device_id={device}").json()["undo"]  # noqa: E731
    own = {"X-Device-Id": "desk"}
    done = app.client.post(f"{API}/scan/session/commit", json={"collection": "main.json", "items": now(app, "a")}, headers=own).json()
    assert steps("desk")[0]["operation_id"] == done["operation_id"] and steps("desk")[0]["summary"].startswith("Saved")
    again = app.client.post(f"{API}/scan/session/commit", json={"collection": "main.json", "items": now(app, "a")})
    assert again.json()["code"] == "already_saved"
    revision = app.scanner.session.item("b").revision
    answered = app.client.post(f"{API}/review/items/b/resolve", json={"revision": revision, "first_edition": True, "edition_for_all": True}, headers=own)
    assert answered.status_code == 200
    app.scanner.session.release_camera("desk")
    send(app.client, name="p3", device_id="phone")
    app.scanner.work()
    assert [(s["scope"], s["summary"].split()[0]) for s in steps("desk")][:2] == [("review", "Answered"), ("scan", "Saved")]
    assert [s["summary"].split()[0] for s in steps("phone")] == ["Scanned"]
    assert app.client.post(f"{API}/review/items/b/resolve", json={"revision": 1, "edition_for_all": True}).status_code == 422


@pytest.mark.parametrize("page", ["scan", "review"])
def test_an_answer_is_a_step_of_the_page_where_it_was_given(app, page):
    app.scanner.engine.answers = [shows(seen("a", reason="rarity", rarity=value(None, options=("Common",)))), shows(seen("b"))]
    for number in (1, 2):
        send(app.client, name=f"p{number}", device_id="desk")
    app.scanner.work()
    own = {"X-Device-Id": "desk", "X-Scan-Page": page}
    body = {"revision": app.scanner.session.item("a").revision, "rarity": "Common"}
    assert app.client.post(f"{API}/review/items/a/resolve", json=body, headers=own).status_code == 200
    first = app.client.get(f"{API}/scan/session?device_id=desk").json()["undo"][0]
    assert (first["scope"], first["summary"].split()[0]) == (page, "Answered")


def test_a_saved_card_corrected_to_another_card_keeps_its_scan(app, monkeypatch):
    scans = CardScans(app.collections)
    monkeypatch.setattr(scanning.scan_saver, "_card_scans", scans)
    monkeypatch.setattr(operations_module, "operations", scanning.scan_saver.operations())
    app.scanner.engine.picture = lambda _id: SimpleNamespace(jpeg=jpeg(3))
    app.scanner.scan(shows(seen("a")))

    def save():
        (item,) = app.client.get(f"{API}/scan/items").json()["items"]
        done = app.client.post(f"{API}/scan/session/commit", json={"collection": "main.json", "items": [{"id": "a", "revision": item["revision"]}]})
        app.scanner.work()
        return done.json()["operation_id"], [scan for scan in scans.all() if not scan["hidden"]]

    operation, (before,) = save()
    assert app.client.post(f"{API}/undo", json={"operation_id": operation}).status_code == 200
    app.scanner.work()
    (item,) = app.client.get(f"{API}/scan/items").json()["items"]
    other = next(one for one in app.client.get(f"{API}/scan/printings?card_id=2").json()["printings"] if one["set_code"] == "AAA-EN002")
    assert app.client.patch(f"{API}/scan/items/a", json={"revision": item["revision"], "card_id": 2, "printing_id": other["id"]}).status_code == 200
    _, (after,) = save()
    assert (after["scan_id"], after["card_id"], after["printing"]["set_code"], bool(after["link"])) == (before["scan_id"], 2, "AAA-EN002", True)
    assert app.client.get(f"{API}/scan/session").json()["counts"]["pictures_missing"] == 0


def test_the_edition_is_one_question_for_the_session(app):
    url = f"{API}/scan/session"
    app.scanner.scan(shows(seen(card_id=2, reason="edition", first_edition=value(None, options=(True,)))))
    assert app.client.get(url).json()["counts"]["asks_edition"] == 1
    assert app.client.get(f"{API}/review/items").json()["items"][0]["looks_first"] is True
    assert app.client.patch(url, json={"sound": False}).json()["undo_id"] is None
    said = app.client.patch(url, json={"same_for_all": {"first_edition": True}}).json()
    assert (said["counts"]["asks_edition"], said["counts"]["ready"], said["undo"][0]["id"]) == (0, 1, said["undo_id"])
    assert app.client.get(url).json()["undo_id"] is None
    assert app.client.post(f"{API}/scan/session/undo", json={"id": said["undo_id"]}).status_code == 200
    assert app.client.get(url).json()["counts"]["asks_edition"] == 1


def test_correcting_and_removing(app):
    for name in "ab":
        app.scanner.scan(shows(seen(name)), began="laid")
    printings = app.client.get(f"{API}/scan/printings?card_id=2").json()["printings"]
    other = {"printing_id": printings[0]["id"], "card_id": 2, "revision": 1}
    german = app.client.patch(f"{API}/scan/items/b", json={**other, "language": "de"}).json()
    assert (german["set_code"], german["language"]) == ("AAA-DE002", "DE")
    german = app.client.patch(f"{API}/scan/items/b", json={"printing_id": printings[0]["id"], "revision": german["revision"], "condition": "Good"}).json()
    assert (german["set_code"], german["language"], german["condition"]) == ("AAA-DE002", "DE", "Good")
    typed = {"set_code": "AAA-EN002", "rarity": "Common"}
    german = app.client.patch(f"{API}/scan/items/b", json={**typed, "revision": german["revision"]}).json()
    assert (german["set_code"], german["language"], german["condition"]) == ("AAA-DE002", "DE", "Good")  # only `language` changes the language
    german = app.client.patch(f"{API}/scan/items/b", json={"set_code": "AAA-002", "rarity": "Common", "revision": german["revision"]}).json()
    assert (german["set_code"], german["language"], german["new_printing"]) == ("AAA-DE002", "DE", False)  # it means AAA-EN002
    refused = app.client.patch(f"{API}/scan/items/b", json={"language": "FR", "revision": german["revision"]})
    assert (refused.status_code, refused.json()["code"], refused.json()["field"]) == (422, "contradiction", "language")
    changed = app.client.patch(f"{API}/scan/items/a", json=other).json()
    assert (changed["name"], changed["set_code"], changed["language"], changed["image_id"]) == ("Test Trap", "AAA-EN002", "EN", 2)
    batch = {"action": "change", "items": now(app, "a", "b"), "language": "FR"}
    assert app.client.post(f"{API}/scan/items/batch", json=batch).json()["code"] == "contradiction"
    stale = app.client.patch(f"{API}/scan/items/a", json={"revision": 1, "condition": "Good"})
    assert (stale.status_code, stale.json()["code"]) == (409, "item_changed")
    assert app.client.post(f"{API}/scan/items/b/copy").status_code == 201
    changed = app.client.post(f"{API}/scan/items/batch", json={"action": "change", "items": now(app, "a", "b"), "condition": "Good"}).json()
    assert [item["condition"] for item in changed["items"]] == ["Good", "Good"]
    removed = app.client.post(f"{API}/scan/items/batch", json={"action": "remove", "items": now(app, "a", "b")}).json()
    assert removed["changed"] == 2
    assert app.client.post(f"{API}/scan/session/undo", json={"id": removed["undo_id"]}).json()["item_ids"] == ["a", "b"]
    assert app.client.get(f"{API}/scan/session/export").json()["items"][0]["id"] == "a"
    assert app.client.request("DELETE", f"{API}/scan/session").json()["removed"] == 3


def test_delete_all_takes_the_questions_too(app):
    for name, asks in (("a", {}), ("b", {"reason": "rarity"}), ("c", {"card_id": 2})):
        app.scanner.scan(shows(seen(name, **asks)))
    app.scanner.send()  # waits to be read
    app.client.post(f"{API}/scan/session/commit", json={"items": now(app, "a"), "collection": "main.json"})
    held = app.collections.load_collection("main.json").model_dump()
    gone = app.client.request("DELETE", f"{API}/scan/session?everything=true").json()
    assert (gone["removed"], gone["in_review"]) == (2, 0)
    assert app.client.get(f"{API}/scan/items").json()["total"] == app.client.get(f"{API}/scan/session").json()["counts"]["waiting_pictures"] == 0
    assert app.collections.load_collection("main.json").model_dump() == held
    app.client.post(f"{API}/scan/session/undo", json={"id": gone["undo_id"]})
    assert {item["id"] for item in app.client.get(f"{API}/scan/items").json()["items"]} == {"b", "c"}
    assert app.client.get(f"{API}/review/items/b").json()["asks"]["field"] == "rarity"
    assert app.client.get(f"{API}/review/items/b/frame").status_code == 200


def test_review_steps(app):
    for name in "abc":
        app.scanner.scan(shows(seen(name, reason="rarity", rarity=value(None))))
    review = f"{API}/review"
    assert app.client.post(f"{review}/items/a/skip").json()["status"] == "pending"  # outdated: the card stays open
    assert app.client.post(f"{review}/items/a/discard", json={"revision": now(app, "a")[0]["revision"]}).json()["status"] == "discarded"
    assert app.client.post(f"{review}/items/b/discard", json={"revision": now(app, "b")[0]["revision"]}).json()["status"] == "discarded"
    assert app.client.post(f"{review}/items/b/reopen").json()["status"] == "pending"
    assert app.client.get(f"{review}/groups").json()["groups"][0]["quantity"] == 2
    body = {"action": "resolve", "items": now(app, "b", "c"), "answer": {"rarity": "Common", "image_id": 1}}
    assert app.client.post(f"{review}/batch", json=body).json()["changed"] == 2
    assert app.client.post(f"{review}/batch", json={"action": "accept_confident"}).json()["changed"] == 0
    assert app.client.post(f"{review}/undo", json={}).json()["scope"] == "review"
    assert app.client.get(f"{review}/items?state=all").json()["by_question"] == {"rarity": 3}
    assert app.client.delete(f"{review}/frames?completed=true").json() == {"deleted": 1}
    assert app.client.delete(f"{review}/frames").status_code == 422


def test_a_too_large_upload_is_refused_before_it_has_arrived(app):
    arrived = []

    async def receive():
        arrived.append(1 << 20)
        return {"type": "http.request", "body": b"x" * (1 << 20), "more_body": True}  # it never ends

    with pytest.raises(ApiError) as refused:
        asyncio.run(send_capture(Request({"type": "http", "method": "POST", "headers": []}, receive)))
    assert refused.value.status_code == 413 and len(arrived) == 11

    form = {"Content-Type": "multipart/form-data; boundary=b"}
    answer = app.client.post(f"{API}/scan/captures", content=b"x" * (11 << 20), headers=form)
    assert (answer.status_code, answer.json()["code"]) == (413, "too_large")
    assert app.client.post(f"{API}/scan/captures", content=b"--b\r\nbroken", headers=form).status_code == 422
    assert app.client.post(f"{API}/scan/captures", files={"frame": ("a.jpg", jpeg())}).json()["field"] == "meta"
    assert app.client.post(f"{API}/scan/captures", data={"meta": "{}"}).status_code == 422


def test_undo_in_an_answer_is_this_change_or_nothing(app):
    app.scanner.scan(shows(seen("a")))
    app.scanner.scan(shows(seen("b", reason="rarity", rarity=value(None))))
    same = app.client.patch(f"{API}/scan/items/a", json={"condition": "Near Mint", "revision": now(app, "a")[0]["revision"]}).json()
    assert same["undo_id"] is None  # not "Scanned Test Dragon", which would remove the card
    batch = {"action": "change", "condition": "Near Mint", "items": now(app, "a", "b")}
    assert app.client.post(f"{API}/scan/items/batch", json=batch).json()["undo_id"] is None
    copy = app.client.post(f"{API}/scan/items/a/copy").json()
    assert copy["undo_id"] == app.scanner.session.undo_list()[0]["id"]
    (answered,) = app.client.post(f"{API}/review/items/b/resolve", json={"rarity": "Common", "image_id": 1, "revision": now(app, "b")[0]["revision"]}).json()["items"]
    undone = app.client.post(f"{API}/scan/session/undo", json={"id": answered["undo_id"]})  # the scan page takes back an answer
    assert undone.json()["scope"] == "review" and app.scanner.session.item("b").state == "needs_review"
    assert app.client.get(f"{API}/scan/items").json()["items"][0]["undo_id"]  # looking at a card names its latest change


def test_discarding_a_picture_names_its_undo_step(app):
    send(app.client, name="waits")
    answer = app.client.post(f"{API}/scan/captures/waits", json={"action": "discard"}).json()
    assert answer["state"] == "done"
    app.client.post(f"{API}/scan/session/undo", json={"id": answer["undo_id"]})
    assert app.client.get(f"{API}/scan/captures/waits").json()["state"] == "waiting"


def test_an_answer_never_counts_for_a_card_that_was_not_seen(app):
    """While the group stands on the page, a further picture shows that one of its cards is another card."""
    unread = dict(reason="rarity", rarity=value(None))
    for name in "ab":
        app.scanner.scan(shows(seen(name, **unread)))
    (group,) = app.client.get(f"{API}/review/groups").json()["groups"]
    app.scanner.scan(shows(seen("b", **unread, card_id=2, name="Test Trap", set_code=value("AAA-EN002"), image_id=2)))
    cards = app.scanner.items()
    for body in ({"action": "resolve", "answer": {"rarity": "Common", "image_id": 1}}, {"action": "discard"}, {"action": "accept_confident"}):
        answer = app.client.post(f"{API}/review/batch", json={**body, "items": group["items"]})
        assert (answer.status_code, answer.json()["code"]) == (409, "item_changed")
        assert [item["id"] for item in answer.json()["current"]["items"]] == ["b"]
    for route, body in (("resolve", {"rarity": "Common"}), ("discard", {})):
        url = f"{API}/review/items/b/{route}"
        assert app.client.post(url, json=body).status_code == 422  # the revision is not optional
        assert app.client.post(url, json={**body, "revision": 99}).status_code == 409
    for body in ({"action": "remove"}, {"action": "change", "storage": "Box"}):
        assert app.client.post(f"{API}/scan/items/batch", json={**body, "items": group["items"]}).status_code == 409
    assert app.scanner.items() == cards
    # A single card was looked at: the answer counts for the one that was on the page, not for what was read since.
    late = app.client.get(f"{API}/scan/items").json()["items"][1]
    assert late["revision"] > 1 > late["person_revision"]
    answer = app.client.post(f"{API}/review/items/b/resolve", json={"rarity": "Common", "image_id": 1, "revision": 1})
    assert answer.status_code == 200, answer.json()
    assert app.scanner.session.item("b").model_dump(include={"name", "set_code", "state"}) == {"name": "Test Dragon", "set_code": "AAA-EN001", "state": "ready"}


def test_a_full_disk_says_so(app, monkeypatch):
    monkeypatch.setattr(app.scanner.session, "take_camera", lambda *_: (_ for _ in ()).throw(OSError(28, "No space left on device")))
    answer = app.client.post(f"{API}/scan/session/camera", json={"device_id": "phone"})
    assert (answer.status_code, answer.json()["code"]) == (507, "not_saved")


ROUTES = [("PATCH", "/scan/session"), ("DELETE", "/scan/session"), ("POST", "/scan/session/camera"), ("DELETE", "/scan/session/camera?device_id=x"),
          ("POST", "/scan/session/older"), ("POST", "/scan/session/commit"), ("POST", "/scan/session/undo"), ("POST", "/scan/captures"), ("POST", "/scan/captures/x"),
          ("PATCH", "/scan/items/a"), ("POST", "/scan/items/batch"), ("POST", "/scan/items/a/copy"),
          ("POST", "/scan/items/product"), ("POST", "/scan/items/a/take-out"), ("POST", "/review/items/a/resolve"),
          ("POST", "/review/items/a/skip"), ("POST", "/review/items/a/discard"), ("POST", "/review/items/a/reopen"), ("POST", "/review/batch"),
          ("DELETE", "/review/frames?completed=true"), ("POST", "/review/undo")]
READS = ["/scan/session", "/scan/session/export", "/scan/items", "/scan/printings?card_id=1", "/scan/items/a/frame", "/scan/items/a/products",
         "/scan/captures/x",
         "/scan/captures/x/picture", "/review/items", "/review/groups", "/review/items/a", "/review/items/a/frame"]
# For the check that no route is without such a test (tests/test_api_storage_settings_coverage.py).
SCOPE_TABLE = {(method, API + path.partition("?")[0].replace("/items/a", "/items/{item_id}").replace("/captures/x", "/captures/{capture_id}"))
               for method, path in [*ROUTES, *(("GET", path) for path in READS)]}


@pytest.mark.parametrize("method, path", ROUTES)
def test_changing_needs_the_write_scope(app, method, path):
    app.scanner.scan(shows(seen("a", reason="rarity")))
    client, before = app.browser(signed_in=False), app.scanner.session.state
    assert client.request(method, API + path, json={}).status_code == 401
    assert client.request(method, API + path, json={}, headers=app.bearer("read")).status_code == 403
    assert app.scanner.session.state is before


@pytest.mark.parametrize("path", READS)
def test_looking_needs_the_read_scope(app, path):
    assert app.browser(signed_in=False).get(API + path).status_code == 401
    assert app.browser(signed_in=False).get(API + path, headers=app.bearer("read")).status_code in (200, 404)


def test_the_collection_for_new_cards_keeps_its_place_under_a_new_name(app):
    scanning.scan_session.update_settings({"collection": "main.json"})
    scanning._collection_renamed("other.json", "else.json")
    assert scanning.scan_session.state.settings.collection == "main.json"
    scanning._collection_renamed("main.json", "new.json")
    assert scanning.scan_session.state.settings.collection == "new.json"


OLD_GERMAN = {  # what the older scanner kept of a German card
    "rarities compared with the English printing": {
        "localized": {"language": "DE", "title_language": "DE", "physical_code": "AAA-DE001", "reference_code": "AAA-EN001"},
        "finish": {"card_id": 1, "set_code": "AAA-DE001", "suggested": [], "printings": [
            {"set_code": "AAA-DE001", "rarity": rarity, "image_id": 1, "variant_id": None} for rarity in ("Common", "Ultra Rare")]}},
    "only the name was read": {"localized": {"language": "DE", "title_language": "DE"}, "signals": ["title"]},
}


@pytest.mark.parametrize("listed", [False, True])
@pytest.mark.parametrize("kept", OLD_GERMAN.values(), ids=OLD_GERMAN)
def test_an_old_question_whose_rarities_are_known_from_the_english_printing_can_be_answered(app, monkeypatch, kept, listed):
    """``listed``: the catalog has the German printing by now, so saving the card must not add it."""
    cards = catalog()
    if listed:
        cards["en"][0].card_sets.append(cards["en"][0].card_sets[1].model_copy(update={"set_code": "AAA-DE001", "variant_id": "german"}))
    queue = ReviewQueueService(str(app.tmp / "review_queue.json"))
    entry = queue.enqueue(card_id=1, name="Test Dragon", language="DE", field_confidences={"language": 1.0}, reason="ambiguous_rarity", raw_metadata={"hybrid": kept})
    scanner = Scanner(app.tmp / "old", old_queue=lambda: queue)
    desk = ReviewDesk(scanner.session, lambda: cards, lambda: queue)
    monkeypatch.setattr(scanning, "scan_session", scanner.session)
    monkeypatch.setattr(scanning, "review_desk", desk)
    monkeypatch.setattr(ygo_service, "_cards_cache", cards)  # what the older rules ask
    url = f"{API}/review/items/review-{entry.id}"
    answer = app.client.get(url)
    assert answer.status_code == 200, answer.text
    choices = {choice["rarity"]: choice for choice in answer.json()["choices"] if choice["set_code"] == "AAA-DE001"}
    if listed:
        assert choices["Common"]["source"] in ("saved", "catalog")
    else:
        assert {rarity: choice["source"] for rarity, choice in choices.items()} == {"Common": "region", "Ultra Rare": "region"}
    done = app.client.post(f"{url}/resolve", json={"choice_id": choices["Common"]["id"], "first_edition": False, "image_id": 1, "revision": answer.json()["revision"]})
    assert done.status_code == 200, done.text
    [item] = done.json()["items"]
    assert (item["set_code"], item["rarity"], item["language"], item["new_printing"]) == ("AAA-DE001", "Common", "DE", not listed)


@pytest.mark.parametrize("read, confidence, for_all, offered", [
    ("1st Edition", .95, None, True), ("Unlimited", .9, None, False), ("Unknown", 0., None, None), ("Uncertain", .45, None, None), ("Unknown", 0., True, True)])
def test_an_edition_the_older_scanner_read_is_not_asked_again(app, monkeypatch, read, confidence, for_all, offered):
    """Whichever printing is chosen: the line was read on the card. What was not read is not made up."""
    queue = ReviewQueueService(str(app.tmp / "review_queue.json"))
    entry = queue.enqueue(card_id=1, name="Test Dragon", edition=read, first_edition=read == "1st Edition", reason="low_confidence",
                          field_confidences={"edition": confidence}, raw_metadata={"hybrid": {"signals": ["title"]}})
    scanner = Scanner(app.tmp / "old", old_queue=lambda: queue)
    monkeypatch.setattr(scanning, "scan_session", scanner.session)
    monkeypatch.setattr(scanning, "review_desk", ReviewDesk(scanner.session, catalog, lambda: queue))
    if for_all is not None:
        scanner.session.update_settings({"same_for_all": {"first_edition": for_all}})
    answer = app.client.get(f"{API}/review/items/review-{entry.id}").json()
    assert (answer["suggested"]["choice_id"], answer["suggested"]["first_edition"]) == (None, offered)
