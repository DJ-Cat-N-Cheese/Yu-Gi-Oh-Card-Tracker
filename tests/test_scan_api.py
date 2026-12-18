"""Photo scan API (#575): validation, missing scanner deps, real card photos, commit, event loop."""

import asyncio
import base64
import os
import threading
import time

import httpx
import pytest
from fastapi.testclient import TestClient
from nicegui.storage import set_storage_secret

import main
from src.api import common, routes_scan
from src.core.audit import audit
from src.core.models import Collection
from src.services import auth_middleware, scan_api
from src.services.api_key_service import ApiKeyService, FailedAttemptLimiter
from tests.api_coverage_helpers import build_env

# tests/conftest.py runs tests in a temporary directory; card images live in the checkout.
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
IMAGES = os.path.join(REPO, "data", "images")
REAL_LOAD = type(common.ygo_service).load_card_database.__get__(common.ygo_service)
ASH, CAT, ABAKI = 14558127, 24140059, 12694768


def have_images(*ids):
    return scan_api.SCANNER_AVAILABLE and all(os.path.exists(os.path.join(IMAGES, f"{i}.jpg")) for i in ids)


needs_scanner = pytest.mark.skipif(not have_images(ASH, CAT, ABAKI),
                                   reason="scanner dependencies or local card images (data/images) not available")


@pytest.fixture
def api(tmp_path, monkeypatch):
    """main.app with an isolated key store, collections dir, audit log and the real card database."""
    env = build_env(tmp_path, monkeypatch)
    monkeypatch.setattr(common.ygo_service, "load_card_database", REAL_LOAD)
    set_storage_secret("test-storage-secret-that-is-at-least-32-characters")
    keys = ApiKeyService(tmp_path / "api_keys.json")
    monkeypatch.setattr(auth_middleware, "api_key_service", keys)
    monkeypatch.setattr(auth_middleware, "api_key_auth_limiter", FailedAttemptLimiter(max_failures=50))
    env.pm.save_collection(Collection(name="Main"), "main.json")
    write = keys.create_key("scan-agent", "write").key
    client = TestClient(main.app)
    client.headers["Authorization"] = f"Bearer {write}"
    env.client, env.key = client, write
    yield env
    client.close()
    audit.set_directory(None)


def photo(card_id, *, mode="table", rotate_to=0):
    """A synthetic 'phone photo' of a cached card image: on a table, tilted, or cropped to the card."""
    import cv2
    import numpy as np

    card = cv2.imread(os.path.join(IMAGES, f"{card_id}.jpg"))
    card = cv2.resize(card, None, fx=2.5, fy=2.5, interpolation=cv2.INTER_CUBIC)
    if mode == "cropped":
        frame = card
    else:
        h, w = card.shape[:2]
        frame = np.full((int(h * 1.6), int(w * 1.6), 3), (40, 90, 60), np.uint8)
        frame[int(h * 0.3):int(h * 0.3) + h, int(w * 0.3):int(w * 0.3) + w] = card
        if mode == "tilted":
            m = cv2.getRotationMatrix2D((frame.shape[1] / 2, frame.shape[0] / 2), 12, 1.0)
            frame = cv2.warpAffine(frame, m, (frame.shape[1], frame.shape[0]), borderValue=(40, 90, 60))
    if rotate_to == 90:
        frame = cv2.rotate(frame, cv2.ROTATE_90_COUNTERCLOCKWISE)
    return cv2.imencode(".jpg", frame)[1].tobytes()


# --------------------------------------------------------------------------- no ML needed

def test_upload_validation(api):
    c = api.client
    assert c.post("/api/v1/scan", content=b"GIF89a" + b"\0" * 64, headers={"Content-Type": "image/gif"}).status_code == 415
    assert c.post("/api/v1/scan", content=b"").status_code == 400
    too_big = c.post("/api/v1/scan", content=b"\xff\xd8\xff" + b"\0" * 32,
                     headers={"Content-Type": "image/jpeg", "Content-Length": str(11 * 1024 * 1024)})
    assert too_big.status_code == 413
    assert c.post("/api/v1/scan", json={"image_base64": "not base64!"}).status_code == 400
    assert c.post("/api/v1/scan?rotation=45", content=b"\xff\xd8\xff").status_code == 400
    if scan_api.SCANNER_AVAILABLE:  # a JPEG header with nothing behind it cannot be decoded
        bad = c.post("/api/v1/scan", content=b"\xff\xd8\xff" + b"\0" * 64, headers={"Content-Type": "image/jpeg"})
        assert bad.status_code == 422
    assert c.post("/api/v1/scan/nope/commit", json={"collection": "main.json"}).status_code == 404


def test_missing_scanner_dependencies_report_503(api, monkeypatch):
    monkeypatch.setattr(scan_api, "SCANNER_AVAILABLE", False)
    monkeypatch.setattr(scan_api, "_missing_modules", lambda: ["easyocr", "ultralytics"])
    state = api.client.get("/api/v1/scan/status").json()
    assert state["available"] is False and state["missing"] == ["easyocr", "ultralytics"]
    r = api.client.post("/api/v1/scan", content=b"\xff\xd8\xff" + b"\0" * 64, headers={"Content-Type": "image/jpeg"})
    assert r.status_code == 503 and "easyocr" in r.json()["detail"]["message"]
    with pytest.raises(scan_api.ScannerUnavailable):
        scan_api.identify(b"\xff\xd8\xff")


def test_scans_run_off_the_event_loop(api, monkeypatch):
    """A slow scan must not block other requests (the UI shares the event loop)."""
    def slow_identify(data, **kwargs):
        time.sleep(1.0)
        return {"scan_id": "x", "thread": threading.current_thread().name}

    monkeypatch.setattr(scan_api, "identify", slow_identify)
    transport = httpx.ASGITransport(app=main.app)
    headers = {"Authorization": f"Bearer {api.key}", "Content-Type": "image/jpeg"}

    async def run():
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            started = time.monotonic()
            scans = [asyncio.create_task(client.post("/api/v1/scan", content=b"\xff\xd8\xff" + b"\0" * 64, headers=headers))
                     for _ in range(2)]
            await asyncio.sleep(0.1)
            status_response = await client.get("/api/v1/scan/status", headers=headers)
            status_elapsed = time.monotonic() - started
            results = await asyncio.gather(*scans)
            return status_response, status_elapsed, results

    status_response, status_elapsed, results = asyncio.run(run())
    assert status_response.status_code == 200 and status_elapsed < 0.8
    assert all(r.status_code == 200 for r in results)
    assert all(r.json()["thread"] != threading.main_thread().name for r in results)


# --------------------------------------------------------------------------- real pipeline

@needs_scanner
def test_identifies_real_card_photos_and_commits_the_chosen_candidate(api, monkeypatch):
    # The pipeline reads data/images and its art-index cache relative to the working directory.
    # Collections, keys and the audit log stay isolated by the fixture.
    monkeypatch.chdir(REPO)
    c = api.client
    r = c.post("/api/v1/scan", files={"file": ("ash.jpg", photo(ASH), "image/jpeg")})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["card_detected"] and body["best"]["card_id"] == ASH and body["photo_stored"] is False
    best = body["best"]
    assert {"card_id", "set_code", "rarity", "language", "confidence", "why", "rank"} <= set(best)
    assert any("name" in reason or "artwork" in reason for reason in best["why"])

    tilted = c.post("/api/v1/scan", content=photo(ABAKI, mode="tilted"), headers={"Content-Type": "image/jpeg"}).json()
    assert ABAKI in [cand["card_id"] for cand in tilted["candidates"]]

    cropped = c.post("/api/v1/scan", json={"image_base64": base64.b64encode(photo(CAT, mode="cropped")).decode()}).json()
    assert cropped["best"]["card_id"] == CAT and cropped["added_border"] is True

    sideways = c.post("/api/v1/scan?rotation=90", content=photo(CAT, rotate_to=90),
                      headers={"Content-Type": "image/jpeg"}).json()
    assert sideways["best"]["card_id"] == CAT

    commit = c.post(f"/api/v1/scan/{body['scan_id']}/commit",
                    json={"collection": "main.json", "rank": 1, "quantity": 2, "condition": "Excellent"})
    assert commit.status_code == 201, commit.text
    card = next(x for x in commit.json()["collection"]["cards"] if x["card_id"] == ASH)
    variant = card["variants"][0]
    assert variant["set_code"] == best["set_code"] and variant["entries"][0]["quantity"] == 2
    assert variant["entries"][0]["condition"] == "Excellent"
    entries = [e for e in audit.query(entity_type="collection", limit=50)["items"] if e.get("source") == "scan"]
    assert entries and entries[0]["actor"]["name"] == "scan-agent" and entries[0]["via"] == "api"
    assert c.post(f"/api/v1/scan/{body['scan_id']}/commit", json={"collection": "main.json", "rank": 99}).status_code == 400
