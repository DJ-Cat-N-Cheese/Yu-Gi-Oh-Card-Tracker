"""The scanner lab: what the routes make of ``lab.py``. The recognition itself is replaced; nothing is recognised here."""

import io
import threading
import time
from types import SimpleNamespace

import pytest
from PIL import Image

from src.api import common
from src.services import lab_benchmark, scan_api
from src.services.jobs import jobs
from src.services.scanner import lab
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
    monkeypatch.setattr(scan_api, "status", lambda: {"available": True, "missing": [], "message": "Scanner ready", "art_index": {"items": 7, "building": False}})
    monkeypatch.setattr(lab, "analyze", lambda data, rotation: {**ANALYSIS, "total_ms": float(rotation)})
    monkeypatch.setattr(lab, "labelled_frames", lambda: [("a", 1)] * len(list(tmp_path.glob("raw/*.jpg"))))
    save = lab.save_label
    monkeypatch.setattr(lab, "save_label", lambda data, card_id: save(data, card_id, str(tmp_path / "raw")))
    monkeypatch.setattr(lab_benchmark, "last", None)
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


def until(met):
    end = time.monotonic() + 5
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
    assert client.post(f"{URL}/benchmark").json()["id"] == job["id"]
    until(lambda: jobs.get(job["id"]).done == 1)
    assert client.post(f"/api/v1/jobs/{job['id']}/cancel").status_code == 200
    go_on.set()
    until(lambda: jobs.get(job["id"]).state == "cancelled")
    assert client.get(URL).json()["benchmark"] is None

    job = client.post(f"{URL}/benchmark", json={"rotation": 180}).json()
    until(lambda: jobs.get(job["id"]).state == "done")
    result = client.get(URL).json()
    assert result["references"] == 7 and result["labelled"] == 1
    assert (result["benchmark"]["rotation"], result["benchmark"]["file"]) == (180, "lab-failures-1.json")
    [failure] = result["benchmark"]["failures"]
    assert (failure["expected"]["name"], failure["found"][0]["card_id"], failure["reason"]) == ("Demo Dragon", 5, "unreadable")

    def broken(rotation, progress):
        raise RuntimeError("no models in /private/place/x")

    monkeypatch.setattr(lab, "run_benchmark", broken)
    job = client.post(f"{URL}/benchmark").json()
    until(lambda: jobs.get(job["id"]).state == "failed")
    assert "/private" not in jobs.get(job["id"]).error


def test_without_the_scanner(client, monkeypatch):
    monkeypatch.setattr(scan_api, "status", lambda: {"available": False, "missing": ["torch"], "message": "Photo scanning needs torch"})
    assert client.get(URL).json()["available"] is False
    assert client.post(f"{URL}/analyse", files={"file": ("a.png", picture())}).status_code == 503
    assert client.post(f"{URL}/index").status_code == 503
