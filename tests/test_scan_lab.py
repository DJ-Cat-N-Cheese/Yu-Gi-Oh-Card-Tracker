"""The scanner lab: what the routes make of ``lab.py``. The recognition itself is replaced; nothing is recognised here."""

import base64
import io
import json
import logging
import os
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from PIL import Image

from src.api import common
from src.services import image_sync, lab_benchmark, lab_camera, lab_pictures, lab_scanner, scan_api, scanning
from src.services.jobs import jobs
from src.services.scanner import field_recording, lab
from tests.scan_helpers import Scanner, frame, jpeg, seen, shows, value
from tests.web_helpers import server  # noqa: F401  (fixture)

URL = "/api/v1/scan/lab"


def picture(kind="PNG", size=(300, 420)):
    out = io.BytesIO()
    Image.new("RGB", size, (10, 20, 30)).save(out, kind)
    return out.getvalue()


ANALYSIS = {
    "card_detected": True, "total_ms": 12.5,
    "steps": {"quad": "data:image/jpeg;base64,AA==", "quad_found": True, "art": None,
              "ocr": {"set_code": "DEM-EN001", "name": None, "passcode": 1001, "raw": "x"},
              "corrections": [{"kind": "code", "read": "DEM-ENOO1", "status": "corrected", "value": "DEM-EN001", "options": ("DEM-EN001",)}]},
    "methods": [{"method": "Artwork", "top": [{"card_id": 1001, "name": "Demo Dragon", "score": 0.9}], "confident": True, "ms": 3.0}],
    "decision": {"card_id": 1001, "name": "Demo Dragon", "set_code": "DEM-EN001", "card_confident": True, "auto_accept": False,
                 "review_reason": "ambiguous"},
}


@pytest.fixture
def client(server, tmp_path, monkeypatch):  # noqa: F811
    async def cards():
        return []

    monkeypatch.setattr(common, "card_database", cards)
    monkeypatch.setattr(common.ygo_service, "lookup_card_by_id_or_image", lambda n: SimpleNamespace(id=n, name="Demo Dragon") if n == 1001 else None)
    monkeypatch.setattr(scan_api, "status", lambda: {"available": True, "missing": [], "message": "Scanner ready"})
    monkeypatch.setattr(lab, "analyze", lambda data, rotation: {**ANALYSIS, "total_ms": float(rotation)})
    monkeypatch.setattr(lab, "labelled_frames", lambda: [("a", 1)] * len(list(tmp_path.glob("raw/*.jpg"))))
    save = lab.save_label
    monkeypatch.setattr(lab, "save_label", lambda data, card_id: save(data, card_id, str(tmp_path / "raw")))
    monkeypatch.setattr(lab_benchmark, "last", None)
    monkeypatch.setattr(lab_pictures, "last", None)
    browser = server.browser(signed_in=False)
    browser.headers.update(server.bearer("admin"))
    return browser


def test_only_an_admin(server):  # noqa: F811
    plain = server.browser(signed_in=False)
    for scope in ("read", "write"):
        key = server.bearer(scope)
        assert plain.get(URL, headers=key).status_code == 403
        for path in ("analyse", "labels?card_id=1", "benchmark", "index"):
            assert plain.post(f"{URL}/{path}", headers=key).status_code == 403
        assert plain.get(f"{URL}/scanner", headers=key).status_code == 403
        assert plain.put(f"{URL}/limits/SLOW", json={"value": 1}, headers=key).status_code == 403


def test_what_the_scanner_sees(client):
    found = client.post(f"{URL}/analyse?rotation=90", files={"file": ("a.png", picture())}).json()
    assert (found["name"], found["sure"], found["reason"], found["total_ms"]) == ("Demo Dragon", False, "ambiguous", 90)
    assert [one["title"] for one in found["pictures"]] == ["Card found"] and found["text"]["passcode"] == "1001"
    assert client.post(f"{URL}/analyse?rotation=45", files={"file": ("a.png", picture())}).status_code == 422
    assert client.post(f"{URL}/analyse", files={"file": ("a.png", b"\x89PNG\r\n\x1a\nnothing")}).status_code == 422
    assert client.post(f"{URL}/analyse", files={"file": ("a.txt", b"hello")}).status_code == 415
    assert client.post(f"{URL}/analyse", files={"file": ("a.png", picture(size=(8000, 6000)))}).status_code == 413


def test_a_picture_with_the_right_answer_is_kept_upright(client, tmp_path):
    first = client.post(f"{URL}/labels?card_id=1001&rotation=90", files={"file": ("a.png", picture())})
    assert first.status_code == 201 and first.json() == {"file": "1001.jpg", "labelled": 1}
    assert client.post(f"{URL}/labels?card_id=1001", files={"file": ("a.jpg", picture("JPEG"))}).json()["file"] == "1001(1).jpg"
    with Image.open(tmp_path / "raw" / "1001.jpg") as kept:
        assert (kept.format, kept.size) == ("JPEG", (420, 300))
    assert client.post(f"{URL}/labels?card_id=5", files={"file": ("a.png", picture())}).status_code == 404


def test_two_who_keep_a_picture_of_the_same_card_at_the_same_moment(tmp_path):
    with ThreadPoolExecutor(12) as pool:
        paths = list(pool.map(lambda n: lab.save_label(b"%d" % n, 1001, str(tmp_path)), range(120)))
    assert len(set(paths)) == 120
    assert {int(open(path, "rb").read()) for path in paths} == set(range(120)) and len(list(tmp_path.iterdir())) == 120


@pytest.fixture
def scanner(monkeypatch):
    monkeypatch.setattr(lab_scanner, "_decisions", deque(maxlen=lab_scanner.KEEP))
    monkeypatch.setattr(lab_scanner, "_limits", {})
    monkeypatch.setattr(lab_scanner, "_changed", {})
    return lab_scanner


def test_the_last_decisions_of_the_camera_and_why(client, scanner):
    for number in range(60):
        scanner.decided(True, card=f"Card {number}")
    scanner.decided(False, "blurry", measured={"sharpness": 3.14159})
    found = client.get(f"{URL}/scanner").json()["decisions"]
    assert len(found) == 50 and found[1]["card"] == "Card 59"
    assert (found[0]["used"], found[0]["reason"], found[0]["measured"]) == (False, "blurry", {"sharpness": 3.14})


def test_the_log_says_what_became_of_each_picture(client, scanner, monkeypatch, tmp_path):
    monkeypatch.setattr(lab_scanner, "_log", deque(maxlen=lab_scanner.KEEP))
    phone = Scanner(tmp_path)
    phone.scan(shows(seen("a", reason="rarity", rarity=value(None, "unknown", ("Common", "Rare")))), capture_id="first")
    phone.scan([frame(None, accepted=False, reason="blurry")])
    logging.getLogger("src.services.scan_session").warning("The disk is slow")
    lines = client.get(f"{URL}/scanner").json()["log"]
    text = "\n".join(line["text"] for line in lines)
    assert "Picture first: reading" in text and "rarity Common/Rare (unknown)" in text and "asks: rarity" in text and "not used, blurry" in text
    assert [line["text"] for line in lines if line["bad"]] == ["The disk is slow"]
    for number in range(60):
        lab_scanner.note(str(number))
    assert [line["text"] for line in client.get(f"{URL}/scanner").json()["log"]][-1:] == ["59"]
    assert len(lab_scanner.log()) == 50


def test_what_each_text_reader_saw(client, monkeypatch):
    from src.services.scanner import lab

    analyze = lab.analyze

    def both(content, rotation):
        found = analyze(content, rotation)
        found["steps"] = {**found["steps"], "readers": [{"reader": "fast", "ms": 12.5, "lines": [{"text": "DS18-EN001", "confidence": 0.9}]}, {"reader": "doctr", "error": "Not ready"}]}
        return found

    assert client.post(f"{URL}/analyse", files={"file": ("a.png", picture())}).json()["readers"] == []
    monkeypatch.setattr(lab, "analyze", both)
    fast, doctr = client.post(f"{URL}/analyse", files={"file": ("a.png", picture())}).json()["readers"]
    assert fast["lines"] == [{"text": "DS18-EN001", "confidence": 0.9}] and doctr["error"] == "Not ready"


def test_a_limit_of_the_scanner_is_changed_until_the_app_ends(client, scanner):
    used = []
    pause = scanner.Limit("SLOW", "Pause", 0.5, 10, 0.5, 2, used.append)
    scanner.offer(pause)
    [shown] = client.put(f"{URL}/limits/SLOW", json={"value": 3}).json()["limits"]
    assert (shown["value"], shown["default"], used) == (3, 2, [3])
    scanner.offer(pause)  # the engine was made again
    assert used == [3, 3]
    assert client.put(f"{URL}/limits/SLOW", json={"value": 11}).status_code == 422
    assert client.put(f"{URL}/limits/BLUR", json={"value": 1}).status_code == 404
    assert client.put(f"{URL}/limits/SLOW", json={"value": None}).json()["limits"][0]["value"] == 2 and used[-1] == 2


def test_cards_without_a_picture_are_named(client, tmp_path, monkeypatch):
    (tmp_path / "images").mkdir()
    (tmp_path / "images" / "11.jpg").write_bytes(b"x")
    monkeypatch.setattr(image_sync, "IMAGES_DIR", str(tmp_path / "images"))
    monkeypatch.setattr(common.ygo_service, "_cards_cache", {"en": [SimpleNamespace(card_images=[SimpleNamespace(id=n)]) for n in (11, 12, 13)]})
    state = client.get(URL).json()
    assert (state["cards"], state["cards_without_picture"]) == (3, 2)


def until(met):
    end = time.monotonic() + 30
    while not met():
        assert time.monotonic() < end
        time.sleep(0.01)


def test_the_benchmark_tells_its_progress_stops_and_keeps_its_result(client, monkeypatch):
    assert client.post(f"{URL}/benchmark").json()["code"] == "nothing_to_do"
    client.post(f"{URL}/labels?card_id=1001", files={"file": ("a.png", picture())})
    go_on = threading.Event()

    def run(rotation, progress):
        progress(1, 3)
        go_on.wait(5)
        progress(2, 3)
        return {"frames": 3, "rotation": rotation, "top1": 2 / 3, "top5": 1.0, "confident": 2, "confident_precision": 1.0, "median_ms": 9.0,
                "export": "debug/scan_bench/lab-failures-1.json",
                "failures": [{"file": "1001.jpg", "label": 1001, "top": [5, None], "review_reason": None, "error": "unreadable"}]}

    monkeypatch.setattr(lab, "run_benchmark", run)
    job = client.post(f"{URL}/benchmark", json={"rotation": 180}).json()
    assert client.post(f"{URL}/benchmark", json={"rotation": 180}).json()["id"] == job["id"]
    other = client.post(f"{URL}/benchmark", json={"rotation": 90})
    assert (other.status_code, other.json()["code"]) == (409, "benchmark_running") and "180" in other.json()["detail"]
    until(lambda: jobs.get(job["id"]).done == 1)
    assert client.post(f"/api/v1/jobs/{job['id']}/cancel").status_code == 200
    go_on.set()
    until(lambda: jobs.get(job["id"]).state == "cancelled")
    assert client.get(URL).json()["benchmark"] is None

    job = client.post(f"{URL}/benchmark", json={"rotation": 180}).json()
    until(lambda: jobs.get(job["id"]).state == "done")
    result = client.get(URL).json()
    assert result["references"] == 0 and result["labelled"] == 1
    assert (result["benchmark"]["rotation"], result["benchmark"]["file"]) == (180, "lab-failures-1.json")
    [failure] = result["benchmark"]["failures"]
    assert (failure["expected"]["name"], failure["found"][0]["card_id"], failure["reason"]) == ("Demo Dragon", 5, "unreadable")

    def broken(rotation, progress):
        raise RuntimeError("no models in /private/place/x")

    monkeypatch.setattr(lab, "run_benchmark", broken)
    job = client.post(f"{URL}/benchmark").json()
    until(lambda: jobs.get(job["id"]).state == "failed")
    assert "/private" not in jobs.get(job["id"]).error


@pytest.fixture
def pictures(client, tmp_path, monkeypatch):
    """Two cards with a picture, one with a damaged one, one without any."""
    cv2, numpy = pytest.importorskip("cv2"), pytest.importorskip("numpy")
    folder = tmp_path / "pictures"
    folder.mkdir()
    for image_id in (1001, 1002):
        cv2.imwrite(str(folder / f"{image_id}.jpg"), numpy.random.default_rng(image_id).integers(0, 255, (614, 421), numpy.uint8))
    (folder / "1003.jpg").write_bytes(b"half a pict")
    (folder / "1001_high.jpg").write_bytes(b"not for the scanner")
    monkeypatch.setattr(image_sync, "IMAGES_DIR", str(folder))
    cards = [SimpleNamespace(id=number, card_images=[SimpleNamespace(id=number)]) for number in (1001, 1002, 1003, 1004)]
    monkeypatch.setitem(common.ygo_service._cards_cache, "en", cards)
    return folder


def test_card_pictures_are_read_again_and_damaged_ones_are_named(client, pictures):
    before = client.get(URL).json()
    assert (before["references"], before["cards"], before["cards_without_picture"], before["unusable_pictures"]) == (3, 4, 1, None)
    asked = client.post(f"{URL}/index")
    assert asked.status_code == 202 and asked.json()["building"] is True
    job, = [one for one in client.get("/api/v1/jobs").json()["jobs"] if one["kind"] == "scan_pictures"]
    until(lambda: jobs.get(job["id"]).state == "done")
    after = client.get(URL).json()
    assert after["building"] is False and after["unusable_pictures"] == 1 and [one["card_id"] for one in after["unusable"]] == [1003]
    assert jobs.get(job["id"]).done == 3 and (pictures / "1003.jpg").read_bytes() == b"half a pict"        # nothing is changed

    (pictures / "1003.jpg").write_bytes((pictures / "1001.jpg").read_bytes())       # repaired: really read again
    client.post(f"{URL}/index")
    until(lambda: not lab_pictures.running())
    assert client.get(URL).json()["unusable_pictures"] == 0


def test_pressing_twice_reads_them_once_and_it_can_be_stopped(client, pictures, monkeypatch):
    monkeypatch.setattr(lab_pictures, "_read", never_ends)
    assert client.post(f"{URL}/index").status_code == client.post(f"{URL}/index").status_code == 202
    assert len([thread for thread in threading.enumerate() if thread.name == "scan-pictures"]) == 1
    job, = [one for one in client.get("/api/v1/jobs").json()["jobs"] if one["kind"] == "scan_pictures"]
    assert client.post(f"/api/v1/jobs/{job['id']}/cancel").status_code == 200
    until(lambda: jobs.get(job["id"]).state == "cancelled")
    assert client.get(URL).json()["unusable_pictures"] is None and not lab_pictures.running()


def never_ends(pipe, folder, image_ids):
    time.sleep(60)


def dies(pipe, folder, image_ids):
    os._exit(1)


def test_a_reading_that_dies_says_so_and_the_next_one_can_start(client, pictures, monkeypatch):
    monkeypatch.setattr(lab_pictures, "_read", dies)
    client.post(f"{URL}/index")
    until(lambda: not lab_pictures.running())
    job, = [one for one in client.get("/api/v1/jobs").json()["jobs"] if one["kind"] == "scan_pictures"]
    assert (job["state"], job["error"]) == ("failed", "It ended before the last picture.")


def test_they_are_read_at_low_priority_on_one_core(pictures, monkeypatch):
    cv2, calls, sent = pytest.importorskip("cv2"), [], []
    monkeypatch.setattr(os, "nice", lambda by: calls.append(("nice", by)), raising=False)
    monkeypatch.setattr(cv2, "setNumThreads", lambda count: calls.append(("threads", count)))
    lab_pictures._read(SimpleNamespace(send=sent.append), str(pictures), [1001, 1003])
    assert calls == [("nice", 15), ("threads", 1)] and sent == [(2, [1003])]


def test_without_card_pictures_there_is_nothing_to_read(client, tmp_path, monkeypatch):
    monkeypatch.setattr(image_sync, "IMAGES_DIR", str(tmp_path / "none"))
    answer = client.post(f"{URL}/index")
    assert (answer.status_code, answer.json()["code"]) == (409, "nothing_to_do")


def test_without_the_scanner(client, monkeypatch):
    monkeypatch.setattr(scan_api, "status", lambda: {"available": False, "missing": ["torch"], "message": "Photo scanning needs torch"})
    assert client.get(URL).json()["available"] is False
    assert client.post(f"{URL}/analyse", files={"file": ("a.png", picture())}).status_code == 503
    assert client.post(f"{URL}/index").status_code == 503


# --------------------------------------------------------------------------- the camera


CLIP = {"rotation": 90, "browser_ms": 1000.0, "epoch_ms": 1.7e12, "width": 1920, "height": 1080, "source_fps": 25}


@pytest.fixture
def camera(client, tmp_path, monkeypatch):
    """The private folder is one of this test, never the one of the person at this computer."""
    if os.name != "posix":
        pytest.skip("Needs a folder with POSIX rights")
    folder = tmp_path / "private"
    folder.mkdir(mode=0o700)
    monkeypatch.setattr(field_recording.preview, "directory", folder)
    monkeypatch.setattr(field_recording.preview, "latest", folder / "latest.json")
    monkeypatch.setattr(field_recording, "MIN_FREE", 0)
    yield SimpleNamespace(folder=folder, client=client)
    lab_camera.stop()


def piece(sequence, content=b"\x1aE\xdf\xa3video"):
    return {**CLIP, "sequence": sequence, "data": base64.b64encode(content).decode(), "hidden": False}


def record(client):
    started = client.post(f"{URL}/recordings", json={**CLIP, "container": "webm"})
    assert started.status_code == 201, started.text
    return f"{URL}/recordings/{started.json()['id']}", started.json()["id"]


def events(camera, recording):
    lab_camera.in_order(lambda: None)
    return [json.loads(line) for line in (camera.folder / "recordings" / recording / "events.jsonl").read_text().splitlines()]


def test_the_camera_is_for_admins(server, camera):  # noqa: F811
    plain = server.browser(signed_in=False)
    for method, path, body in (("POST", "recordings", {**CLIP, "container": "webm"}), ("POST", "recordings/x/chunks", piece(0)),
                               ("POST", "recordings/x/end", {"reason": "stop"}), ("POST", "picture", None), ("PUT", "picture/x", {}), ("DELETE", "picture/x", None)):
        assert plain.request(method, f"{URL}/{path}", json=body, headers=server.bearer("write")).status_code == 403


def test_a_recording_has_the_form_of_the_old_lab(camera):
    assert camera.client.get(URL).json()["camera"] is True
    url, recording = record(camera.client)
    assert camera.client.post(f"{URL}/recordings", json={**CLIP, "container": "webm"}).json()["code"] == "recording_running"
    assert camera.client.post(f"{url}/chunks", json=piece(0)).status_code == 200
    assert camera.client.post(f"{url}/chunks", json=piece(0)).status_code == 200  # its answer was lost
    assert camera.client.post(f"{url}/chunks", json=piece(3, b"later")).status_code == 422
    found = camera.client.post(f"{URL}/analyse?rotation=90&recording={recording}&browser_ms=1500", files={"file": ("a.jpg", picture("JPEG"))})
    assert found.status_code == 200
    camera.client.post(f"{URL}/analyse?recording=another&browser_ms=1500", files={"file": ("a.jpg", picture("JPEG"))})
    assert camera.client.post(f"{url}/chunks", json=piece(1, b" goes on")).status_code == 200
    for _ in range(2):
        ended = camera.client.post(f"{url}/end", json={"reason": "stop"}).json()
        assert (ended["complete"], ended["attempts"], ended["id"]) == (True, 1, recording)
    folder = camera.folder / "recordings" / recording
    assert (folder / "camera.webm").read_bytes() == b"\x1aE\xdf\xa3video goes on"
    told = events(camera, recording)
    assert sorted(one["event"] for one in told) == ["attempt", "chunk", "chunk", "end", "opened", "result", "start"]
    attempt, result = (next(one for one in told if one["event"] == name) for name in ("attempt", "result"))
    assert (folder / attempt["primary"]).read_bytes() == picture("JPEG")
    assert (result["attempt_id"], result["request_id"]) == (attempt["attempt_id"], attempt["request_id"])
    assert (result["card_id"], result["name"], attempt["rotation"]) == (1001, "Demo Dragon", 90)
    assert all(one.stat().st_mode & 0o777 == 0o600 for one in folder.iterdir())
    assert camera.client.post(f"{url}/chunks", json=piece(2)).status_code == 404


@pytest.mark.parametrize("size, left_out", [((1920, 1440), None), ((2400, 1800), "Attempt too large")])
def test_a_large_picture_never_ends_the_recording(camera, size, left_out):
    url, recording = record(camera.client)
    camera.client.post(f"{url}/chunks", json=piece(0))
    content = io.BytesIO()
    Image.new("RGB", size, "navy").save(content, "JPEG")
    camera.client.post(f"{URL}/analyse?recording={recording}&browser_ms=1500", files={"file": ("a.jpg", content.getvalue())})
    assert camera.client.post(f"{url}/chunks", json=piece(1)).status_code == 200
    ended = camera.client.post(f"{url}/end", json={"reason": "stop"}).json()
    assert (ended["complete"], ended["attempts"]) == (True, 1)
    [attempt] = [one for one in events(camera, recording) if one["event"] == "attempt"]
    assert attempt.get("left_out") == left_out and ("primary" in attempt) is (left_out is None)


def test_a_recording_ends_when_nobody_sends_any_more_or_there_is_no_room(camera):
    url, recording = record(camera.client)
    camera.client.post(f"{url}/chunks", json=piece(0))
    lab_camera.in_order(lab_camera._check, time.monotonic() + lab_camera.QUIET_SECONDS + 1)
    assert events(camera, recording)[-1]["reason"] == "disconnected"
    assert (camera.folder / "recordings" / recording / "camera.partial").exists()
    url, recording = record(camera.client)
    lab_camera._session.limit = lab_camera._session.size + 10
    assert camera.client.post(f"{url}/chunks", json=piece(0)).json()["code"] == "storage_full"
    assert camera.client.post(f"{url}/end", json={"reason": "stop"}).json()["complete"] is False
    record(camera.client)  # the next one can start


def test_hands_free_pictures_of_the_scan_page_are_in_the_recording(camera, tmp_path, monkeypatch):
    phone = Scanner(tmp_path / "scan")
    phone.session.was_read = lab_camera.finish_capture
    monkeypatch.setattr(scanning, "scan_session", phone.session)
    url, recording = record(camera.client)
    camera.client.post(f"{url}/chunks", json=piece(0))

    def send(name, **meta):
        about = {"capture_id": name, "device_id": "phone", "recording": recording, "browser_ms": 1500, "trigger": "auto", **meta}
        return camera.client.post("/api/v1/scan/captures", files={"frame": ("f.jpg", jpeg(), "image/jpeg")}, data={"meta": json.dumps(about)}).json()

    phone.engine.answers = [shows(seen("a", card_id=1, name="Test Dragon")), [frame(None, accepted=False, reason="blurry")], shows(seen("b"))]
    assert send("read")["accepted"] and send("read")["accepted"]  # the second time its answer was lost
    assert send("blurry")["accepted"] and send("other", recording="another")["accepted"]
    phone.work()
    phone.session.update_settings({"paused": True})
    assert send("late")["reason"] == "paused"
    assert camera.client.post(f"{url}/end", json={"reason": "stop"}).json()["attempts"] == 3
    told = events(camera, recording)
    attempts = {one["request_id"]: one for one in told if one["event"] == "attempt"}
    results = {one["request_id"]: one for one in told if one["event"] == "result"}
    assert set(attempts) == {"read", "blurry", "late"}
    assert (results["read"]["name"], results["read"]["attempt_id"]) == ("Test Dragon", attempts["read"]["attempt_id"])
    assert "blurry" in json.dumps(results["blurry"]) and "paused" in json.dumps(attempts["late"])
    assert (camera.folder / "recordings" / recording / attempts["read"]["primary"]).read_bytes() == jpeg()


def test_the_present_picture(camera):
    shared = camera.client.post(f"{URL}/picture").json()["id"]
    assert camera.client.post(f"{URL}/picture").json()["code"] == "sharing_unavailable"
    image = "data:image/jpeg;base64," + base64.b64encode(picture("JPEG")).decode()
    assert camera.client.put(f"{URL}/picture/{shared}", json={"image": image, "rotation": 180}).status_code == 204
    kept = json.loads((camera.folder / "latest.json").read_text())
    assert kept["rotation"] == 180 and base64.b64decode(kept["jpeg"]) == picture("JPEG")
    assert camera.client.put(f"{URL}/picture/{shared}", json={}).status_code == 204
    assert not (camera.folder / "latest.json").exists()
    camera.client.put(f"{URL}/picture/{shared}", json={"image": image})
    lab_camera.in_order(lab_camera._check, time.monotonic() + lab_camera.PICTURE_QUIET_SECONDS + 1)
    assert not (camera.folder / "latest.json").exists()
    assert camera.client.put(f"{URL}/picture/{shared}", json={"image": image}).status_code == 404
    shared = camera.client.post(f"{URL}/picture").json()["id"]
    assert camera.client.delete(f"{URL}/picture/{shared}").status_code == 204


def test_without_the_private_folder_nothing_is_kept(camera):
    camera.folder.chmod(0o755)
    assert camera.client.get(URL).json()["camera"] is False
    assert camera.client.post(f"{URL}/recordings", json={**CLIP, "container": "webm"}).json()["code"] == "recording_unavailable"
    assert camera.client.post(f"{URL}/picture").status_code == 409
    assert list(camera.folder.iterdir()) == []


LAB_ROUTES = {
    ("GET", "/api/v1/scan/lab"),
    ("GET", "/api/v1/scan/lab/scanner"),
    ("PUT", "/api/v1/scan/lab/limits/{name}"),
    ("POST", "/api/v1/scan/lab/analyse"),
    ("POST", "/api/v1/scan/lab/labels"),
    ("POST", "/api/v1/scan/lab/benchmark"),
    ("POST", "/api/v1/scan/lab/index"),
    ("POST", "/api/v1/scan/lab/recordings"),
    ("POST", "/api/v1/scan/lab/recordings/{recording}/chunks"),
    ("POST", "/api/v1/scan/lab/recordings/{recording}/end"),
    ("POST", "/api/v1/scan/lab/picture"),
    ("PUT", "/api/v1/scan/lab/picture/{shared}"),
    ("DELETE", "/api/v1/scan/lab/picture/{shared}"),
}


def test_every_route_of_the_lab_is_for_administrators(server):
    for scope in ("read", "write"):
        key = server.bearer(scope)
        for method, path in LAB_ROUTES:
            assert server.browser(signed_in=False).request(method, path, headers=key).status_code == 403, (method, path, scope)


def test_card_pictures_are_read_also_if_the_priority_cannot_go_lower(monkeypatch, tmp_path):
    pytest.importorskip("cv2")

    def refused(_step):
        raise PermissionError(1, "Operation not permitted")
    monkeypatch.setattr(lab_pictures.os, "nice", refused, raising=False)
    sent = []
    lab_pictures._read(SimpleNamespace(send=sent.append), str(tmp_path), [7])
    assert sent == [(1, [7])]
