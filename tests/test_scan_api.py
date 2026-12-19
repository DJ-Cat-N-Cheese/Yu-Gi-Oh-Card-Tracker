"""Photo scan API (#575): validation, missing scanner deps, real card photos, commit, event loop."""

import asyncio
import base64
import os
import re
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
    return (scan_api.SCANNER_AVAILABLE and os.path.exists(os.path.join(REPO, "data", "db", "card_db.json"))
            and all(os.path.exists(os.path.join(IMAGES, f"{i}.jpg")) for i in ids))


needs_scanner = pytest.mark.skipif(not have_images(ASH, CAT, ABAKI),
                                   reason="scanner dependencies, local card images (data/images) or card database not available")


def _app(tmp_path, monkeypatch, *, real_db):
    env = build_env(tmp_path, monkeypatch)
    if real_db:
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
    return env


@pytest.fixture
def api(tmp_path, monkeypatch):
    """main.app with an isolated key store, collections dir, audit log and the real card database."""
    env = _app(tmp_path, monkeypatch, real_db=True)
    yield env
    env.client.close()
    audit.set_directory(None)


@pytest.fixture
def fake_api(tmp_path, monkeypatch):
    """Like ``api`` but with the helpers' three-card database (no data files, no ML)."""
    env = _app(tmp_path, monkeypatch, real_db=False)
    yield env
    env.client.close()
    audit.set_directory(None)


def bomb_png(side=20000):
    """A valid 1-bit PNG of side x side pixels: about 48 KB on the wire, gigabytes decoded."""
    import struct
    import zlib

    def chunk(kind, payload):
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload))

    row = b"\0" + b"\0" * ((side + 7) // 8)
    packer = zlib.compressobj(9)
    data = b"".join(packer.compress(row) for _ in range(side)) + packer.flush()
    ihdr = struct.pack(">IIBBBBB", side, side, 1, 0, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", data) + chunk(b"IEND", b"")


def fake_scan(card_id=1, set_code="LOB-001", rarity="Ultra Rare", name="Blue-Eyes White Dragon"):
    """Remember a scan result without running the pipeline; returns its scan id."""
    scan_id = "t" + os.urandom(6).hex()
    scan_api._remember({"scan_id": scan_id, "created": time.time(), "language": "EN", "first_edition": False,
                        "commit_lock": threading.Lock(), "committed": None,
                        "candidates": [{"rank": 1, "card_id": card_id, "name": name, "set_code": set_code,
                                        "rarity": rarity, "image_id": card_id, "variant_id": None}]})
    return scan_id


def quantity(pm, filename="main.json"):
    return sum(e.quantity for c in pm.load_collection(filename).cards for v in c.variants for e in v.entries)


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

def scanner_present(monkeypatch):
    """Pretend the optional scanner stack is installed (CI has none of it); the tests that
    use this never reach the models."""
    monkeypatch.setattr(scan_api, "SCANNER_AVAILABLE", True)
    monkeypatch.setattr(scan_api, "status", lambda: {"available": True, "missing": [], "message": "Scanner ready"})


def test_upload_validation(fake_api, monkeypatch):
    scanner_present(monkeypatch)
    monkeypatch.setattr(scan_api, "_manager", lambda: pytest.fail("invalid uploads must not reach the scanner"))
    c = fake_api.client
    assert c.post("/api/v1/scan", content=b"GIF89a" + b"\0" * 64, headers={"Content-Type": "image/gif"}).status_code == 415
    assert c.post("/api/v1/scan", content=b"").status_code == 400
    too_big = c.post("/api/v1/scan", content=b"\xff\xd8\xff" + b"\0" * 32,
                     headers={"Content-Type": "image/jpeg", "Content-Length": str(11 * 1024 * 1024)})
    assert too_big.status_code == 413
    assert c.post("/api/v1/scan", json={"image_base64": "not base64!"}).status_code == 400
    assert c.post("/api/v1/scan?rotation=45", content=b"\xff\xd8\xff").status_code == 400
    # A JPEG signature with nothing behind it has no readable header (Pillow, no decoding).
    bad = c.post("/api/v1/scan", content=b"\xff\xd8\xff" + b"\0" * 64, headers={"Content-Type": "image/jpeg"})
    assert bad.status_code == 422
    assert c.post("/api/v1/scan/nope/commit", json={"collection": "main.json"}).status_code == 404


def test_decompression_bomb_is_refused_from_the_header_without_decoding(fake_api, monkeypatch):
    """R1-01: a ~48 KB PNG declaring 20000x20000 px -> 413, and nothing is ever decoded."""
    data = bomb_png()
    assert len(data) < 100_000

    def no_decode(*args, **kwargs):
        raise AssertionError("imdecode must not run for an oversized image")

    import types

    cv2_stub = types.SimpleNamespace(imdecode=no_decode, IMREAD_COLOR=1)
    monkeypatch.setitem(__import__("sys").modules, "cv2", cv2_stub)
    with pytest.raises(scan_api.ImageTooLarge):
        scan_api.check_dimensions(data)
    with pytest.raises(scan_api.ImageTooLarge):
        scan_api._decode(data)
    monkeypatch.setattr(scan_api, "SCANNER_AVAILABLE", True)
    monkeypatch.setattr(scan_api, "status", lambda: {"available": True, "missing": [], "message": "ok"})
    monkeypatch.setattr(scan_api, "_manager", lambda: pytest.fail("the scanner must not be reached"))
    r = fake_api.client.post("/api/v1/scan", content=data, headers={"Content-Type": "image/png"})
    assert r.status_code == 413 and "megapixels" in r.json()["detail"]
    # Normal sizes still pass the header check.
    assert scan_api.check_dimensions(bomb_png(side=300)) == (300, 300)


def test_api_scans_share_the_scan_page_inference_lock(monkeypatch):
    """R1-06: the API takes the same lock as the Scan page worker around inference."""
    import types

    held = []
    lock = threading.Lock()
    manager = types.SimpleNamespace(scanner=object(), inference_lock=lock)
    monkeypatch.setattr(scan_api, "SCANNER_AVAILABLE", True)
    monkeypatch.setattr(scan_api, "_manager", lambda: manager)
    monkeypatch.setattr(scan_api, "check_dimensions", lambda data: (100, 100))
    monkeypatch.setattr(scan_api, "_decode", lambda data: held.append(("decode", lock.locked())) or "frame")
    monkeypatch.setattr(scan_api, "_run_pipeline", lambda m, f: held.append(("scan", lock.locked())) or
                        {"no_card_detected": True})
    monkeypatch.setattr(scan_api, "_with_border", lambda frame: frame)
    scan_api.identify(b"x")
    assert held[0] == ("decode", True) and all(locked for _, locked in held) and not lock.locked()
    monkeypatch.setattr(scan_api, "QUEUE_TIMEOUT", 0.05)
    with lock:  # the Scan page is busy: the API waits, then reports busy
        with pytest.raises(scan_api.ScannerBusy):
            scan_api.identify(b"x")


def test_commit_rejects_bad_fields_with_422_and_changes_nothing(fake_api):
    """R1-02."""
    c = fake_api.client
    scan_id = fake_scan()
    r = c.post(f"/api/v1/scan/{scan_id}/commit", json={"collection": "main.json", "condition": "Pristine"})
    assert r.status_code == 422 and "condition" in r.text
    r = c.post(f"/api/v1/scan/{scan_id}/commit", json={"collection": "main.json", "language": "XX"})
    assert r.status_code == 422 and "language" in r.text
    assert quantity(fake_api.pm) == 0
    assert scan_api.get_scan(scan_id)["committed"] is None


def test_commit_is_idempotent_per_scan(fake_api):
    """R1-05: a retried commit returns the first result and adds nothing; a different one is 409."""
    c = fake_api.client
    scan_id = fake_scan()
    body = {"collection": "main.json", "rank": 1, "quantity": 2, "condition": "Excellent"}
    first = c.post(f"/api/v1/scan/{scan_id}/commit", json=body)
    assert first.status_code == 201 and first.json()["already_committed"] is False
    assert quantity(fake_api.pm) == 2
    again = c.post(f"/api/v1/scan/{scan_id}/commit", json=body)
    assert again.status_code == 201 and again.json()["already_committed"] is True
    assert again.json()["modified"] is False and again.json()["collection"] == first.json()["collection"]
    assert quantity(fake_api.pm) == 2
    other = c.post(f"/api/v1/scan/{scan_id}/commit", json={**body, "quantity": 3})
    assert other.status_code == 409 and quantity(fake_api.pm) == 2
    adds = [e for e in audit.query(entity_type="collection", limit=50)["items"] if e.get("source") == "scan"]
    assert len(adds) == 1


def test_fuzzy_name_is_labelled_and_alternatives_are_reported():
    """R1-03: an OCR slip close to two real names is fuzzy with an alternative; a unique one is fuzzy alone."""
    from src.services.scanner.pipeline import CardScanner

    scanner = CardScanner.__new__(CardScanner)
    scanner.ensure_validation_data = lambda: None
    scanner.TRANS_TABLE = str.maketrans({})
    names = ["Harvest Angel of Doom", "Harvest Angel of Wisdom", "Ash Blossom & Joyous Spring", "Dark Magician"]
    scanner.valid_card_names_norm = {scanner._normalize_card_name(n): n for n in names}

    assert scanner._match_card_name_detail(["Dark Magician"]) == ("Dark Magician", False, [])
    name, fuzzy, others = scanner._match_card_name_detail(["Ash Blossom Joyous Sprinq"])
    assert (name, fuzzy, others) == ("Ash Blossom & Joyous Spring", True, [])
    name, fuzzy, others = scanner._match_card_name_detail(["Harvest Angel of Wdoom"])
    assert (name, fuzzy, others) == ("Harvest Angel of Doom", True, ["Harvest Angel of Wisdom"])
    assert scanner._match_card_name_texts(["Harvest Angel of Wdoom"]) == name

    from src.services.scanner.models import OCRResult

    ocr = OCRResult(engine="t", raw_text="", card_name=name, card_name_fuzzy=True, card_name_alternatives=others)
    why = scan_api._why({"name": name, "card_id": 1}, {"best_ocr": ocr})
    assert why[0].startswith("fuzzy name: read approximately as") and others[0] in why[0]


def test_weak_art_similarity_is_not_called_a_match():
    """R1-04."""
    weak = scan_api._why({"name": "X", "image_id": 7}, {"art_match_yolo": {"image_id": 7, "score": 0.63, "method": "orb"}})
    strong = scan_api._why({"name": "X", "image_id": 7}, {"art_match_yolo": {"image_id": 7, "score": 0.91}})
    assert weak == ["weak art similarity (orb, score 0.63)"]
    assert strong[0].startswith("artwork matches")


def test_missing_scanner_dependencies_report_503(api, monkeypatch):
    monkeypatch.setattr(scan_api, "SCANNER_AVAILABLE", False)
    monkeypatch.setattr(scan_api, "_missing_modules", lambda: ["easyocr", "ultralytics"])
    state = api.client.get("/api/v1/scan/status").json()
    assert state["available"] is False and state["missing"] == ["easyocr", "ultralytics"]
    r = api.client.post("/api/v1/scan", content=b"\xff\xd8\xff" + b"\0" * 64, headers={"Content-Type": "image/jpeg"})
    assert r.status_code == 503 and "easyocr" in r.json()["detail"]["message"]
    with pytest.raises(scan_api.ScannerUnavailable):
        scan_api.identify(b"\xff\xd8\xff")


def test_scans_run_off_the_event_loop(fake_api, monkeypatch):
    """A slow scan must not block other requests (the UI shares the event loop)."""
    scanner_present(monkeypatch)
    api = fake_api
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

@pytest.fixture
def reference_images(api, monkeypatch):
    """A fixed reference set (#626 R1-02): the three test cards plus the first 60 other images by
    name, copied to a temporary directory, so results don't depend on how many images a checkout has."""
    import shutil

    from src.services.image_manager import image_manager

    ref_dir = api.tmp / "ref-images"
    ref_dir.mkdir()
    wanted = [f"{cid}.jpg" for cid in (ASH, CAT, ABAKI)]
    others = sorted(n for n in os.listdir(IMAGES) if re.fullmatch(r"\d+\.jpg", n) and n not in wanted)[:60]
    for name in wanted + others:
        shutil.copy(os.path.join(IMAGES, name), ref_dir / name)
    manager = scan_api._manager()
    monkeypatch.setattr(manager, "images_dir", str(ref_dir))
    monkeypatch.setattr(image_manager, "images_dir", str(ref_dir))
    monkeypatch.setattr(manager._state, "verifier", None)
    return str(ref_dir)


@needs_scanner
def test_identifies_real_card_photos_and_commits_the_chosen_candidate(api, monkeypatch, reference_images):
    # The pipeline reads data/images and its art-index cache relative to the working directory.
    # Collections, keys and the audit log stay isolated by the fixture.
    monkeypatch.chdir(REPO)
    # Match against the checkout's card database (read only): ygo_api fixed its data dir at
    # import (pytest's temporary cwd), and other tests may leave a fake card list in the cache
    # or a catalog overlay there.
    from src.services import ygo_api
    from src.services.catalog_overlay import OverlayStore

    monkeypatch.setattr(ygo_api, "DB_DIR", os.path.join(REPO, "data", "db"))
    monkeypatch.setattr(common.ygo_service, "_cards_cache", {})
    monkeypatch.setattr(common.ygo_service, "overlay", OverlayStore(lambda: str(api.tmp / "overlay.json")))
    # #613: the art index is built from the checkout's images into a temporary directory
    # (synchronously here; the app builds it in the background on the first scan).
    manager = scan_api._manager()
    monkeypatch.setattr(manager, "debug_dir", str(api.tmp / "scans-debug"))
    monkeypatch.setattr(manager, "art_index", None)
    os.makedirs(manager.debug_dir, exist_ok=True)
    manager._build_art_index()
    indexed = len(manager.art_index or ())
    assert indexed > 1, "every reference image must get its own art vector, not only the first"
    c = api.client
    r = c.post("/api/v1/scan", files={"file": ("ash.jpg", photo(ASH), "image/jpeg")})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["card_detected"] and body["best"]["card_id"] == ASH and body["photo_stored"] is False
    best = body["best"]
    assert {"card_id", "set_code", "rarity", "language", "confidence", "why", "rank"} <= set(best)
    assert any("name" in reason or "artwork" in reason for reason in best["why"])
    if any(name.startswith(f"{ASH}.") for name in manager.art_index.filenames):
        assert any(reason.startswith("artwork matches") for reason in best["why"]), best["why"]
    assert body["art_index"] == {"ready": True, "building": False}

    # #616 R1-01 calibration: degraded copies of indexed images (70 %, blur, JPEG 60) still
    # find themselves above the art-only floor...
    import random

    import cv2
    import numpy as np
    from src.services.scanner import manager as manager_module

    sample = random.Random(616).sample(manager.art_index.filenames, min(25, indexed))
    hits, scores = 0, []
    for name in sample:
        img = cv2.imread(os.path.join(reference_images, name))
        h, w = img.shape[:2]
        img = cv2.GaussianBlur(cv2.resize(img, (int(w * 0.7), int(h * 0.7))), (5, 5), 0)
        img = cv2.imdecode(cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 60])[1], cv2.IMREAD_COLOR)
        top = manager.search_art_index(manager.scanner.extract_yolo_features(
            manager._prepare_art_reference_image(img, name)), top_k=1)[0]
        hits += top["filename"] == name
        scores.append(top["score"])
    assert hits >= len(sample) - 2, f"top-1 {hits}/{len(sample)}"
    assert min(scores) >= manager_module.ART_ONLY_MIN_SCORE, scores
    # ...while a card-shaped photo of something that is not a card (a flyer) proposes no card.
    canvas = np.full((1000, 1300, 3), (40, 90, 60), np.uint8)
    grad = np.linspace(30, 230, 420, dtype=np.uint8)
    flyer = np.stack([grad, grad[::-1], np.full(420, 128, np.uint8)], axis=-1)[None].repeat(612, 0)
    cv2.rectangle(flyer, (0, 0), (419, 611), (15, 15, 15), 14)
    cv2.putText(flyer, "SALE 50%", (30, 60), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (255, 255, 255), 3)
    cv2.putText(flyer, "Contact us today", (30, 470), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (20, 20, 20), 2)
    canvas[120:732, 430:850] = flyer
    non_card = c.post("/api/v1/scan", content=cv2.imencode(".jpg", canvas)[1].tobytes(),
                      headers={"Content-Type": "image/jpeg"}).json()
    assert non_card["card_detected"] is True  # reaches the art match...
    assert non_card["candidates"] == [] and non_card["auto_accept"] is False, non_card  # ...and proposes nothing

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
