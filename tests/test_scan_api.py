"""Photo scan API (#575): validation, what is certain and what is asked, commit, event loop."""

import asyncio
import io
import os
import threading
import time
from types import SimpleNamespace

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

import main
from src.api import common
from src.core.audit import audit
from src.core.models import Collection
from src.services import auth_middleware, scan_api
from src.services.api_key_service import ApiKeyService, FailedAttemptLimiter
from src.services.scan_core import ScanCore
from tests.api_coverage_helpers import build_env
from tests.scan_helpers import EngineError, FakeEngine, ReaderUnavailable, catalog, jpeg, seen, value


def _app(tmp_path, monkeypatch):
    env = build_env(tmp_path, monkeypatch)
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
def fake_api(tmp_path, monkeypatch):
    """main.app with an isolated key store, collections dir, audit log and the helpers' three-card database."""
    env = _app(tmp_path, monkeypatch)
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


# --------------------------------------------------------------------------- no ML needed

def scanner_present(monkeypatch):
    """Pretend the optional scanner stack is installed (CI has none of it); the tests that
    use this never reach the models."""
    monkeypatch.setattr(scan_api, "status", lambda: {"available": True, "missing": [], "message": "Scanner ready"})


def test_upload_validation(fake_api, monkeypatch):
    scanner_present(monkeypatch)
    monkeypatch.setattr(scan_api, "_core", lambda: pytest.fail("invalid uploads must not reach the scanner"))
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

    monkeypatch.setattr(Image.Image, "convert", lambda *_a, **_k: pytest.fail("nothing may be decoded"))
    with pytest.raises(scan_api.ImageTooLarge):
        scan_api.check_dimensions(data)
    with pytest.raises(scan_api.ImageTooLarge):
        scan_api._decode(data, 0)
    monkeypatch.setattr(scan_api, "status", lambda: {"available": True, "missing": [], "message": "ok"})
    monkeypatch.setattr(scan_api, "_core", lambda: pytest.fail("the scanner must not be reached"))
    r = fake_api.client.post("/api/v1/scan", content=data, headers={"Content-Type": "image/png"})
    assert r.status_code == 413 and "megapixels" in r.json()["detail"]
    # Normal sizes still pass the header check.
    assert scan_api.check_dimensions(bomb_png(side=300)) == (300, 300)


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
    assert first.headers["X-OpenYuGi-Undo-Id"].startswith("main.json%23")  # what POST /undo takes
    again = c.post(f"/api/v1/scan/{scan_id}/commit", json=body)
    assert again.status_code == 201 and again.json()["already_committed"] is True
    assert again.json()["modified"] is False and again.json()["collection"] == first.json()["collection"]
    assert quantity(fake_api.pm) == 2
    other = c.post(f"/api/v1/scan/{scan_id}/commit", json={**body, "quantity": 3})
    assert other.status_code == 409 and quantity(fake_api.pm) == 2
    adds = [e for e in audit.query(entity_type="collection", limit=50)["items"] if e.get("source") == "scan"]
    assert len(adds) == 1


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


# --------------------------------------------------------------------------- what the scanner says


class PhotoEngine(FakeEngine):
    """The core as far as a single photo needs it."""

    def read_picture(self, image):
        self.pictures = [*getattr(self, "pictures", []), image]
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


@pytest.fixture
def engine(monkeypatch):
    pytest.importorskip("cv2")  # without it the photo scan says so before it asks the engine
    engine = PhotoEngine()
    core = ScanCore(SimpleNamespace(_cards_cache=catalog()), make_engine=lambda *_a, **_k: engine)
    monkeypatch.setattr(scan_api, "_core", lambda: core)
    engine.core = core
    return engine


def proposal(set_code, rarity, exists=True):
    return SimpleNamespace(set_code=set_code, rarity=rarity, image_id=1, exists=exists)


def test_a_certain_card_has_one_candidate(engine):
    engine.answers = [seen(variant_id="AAA-EN001-Ultra Rare-1", rarity=value("Ultra Rare", options=("Ultra Rare", "Common")), proposal=proposal("AAA-EN001", "Ultra Rare"))]
    result = scan_api.identify(jpeg())
    assert (result["auto_accept"], result["ambiguous"], result["open_questions"], len(result["candidates"])) == (True, False, [], 1)
    best = result["best"]
    assert (best["card_id"], best["set_code"], best["rarity"], best["variant_id"]) == (1, "AAA-EN001", "Ultra Rare", "AAA-EN001-Ultra Rare-1")
    assert (best["language"], best["first_edition"], result["photo_stored"]) == ("EN", False, False)
    assert not engine.metas, "the card on the table is not touched"


def test_a_certain_printing_in_another_language_is_a_candidate_though_the_english_catalog_lacks_it(engine):
    engine.answers = [seen(set_code=value("AAA-DE001"), language=value("DE"), proposal=proposal("AAA-DE001", "Ultra Rare"))]
    result = scan_api.identify(jpeg())
    assert [(row["set_code"], row["language"]) for row in result["candidates"]] == [("AAA-DE001", "DE")]


def test_an_open_printing_offers_the_likely_one_first_and_never_decides(engine):
    engine.answers = [
        seen(reason="set_code", set_code=value(), rarity=value(), open=("set_code", "rarity"), evidence=("name",),
             proposal=proposal("BBB-EN007", "Rare")),
        seen(reason="rarity", rarity=value("Common", "suggested", ("Common", "Ultra Rare")), open=("rarity",)),
        seen(reason="set_code", set_code=value(None, options=("BBB-EN007",)), rarity=value(), open=("set_code",),
             proposal=proposal("XXX-EN001", "Rare", exists=False)),
    ]
    first = scan_api.identify(jpeg())
    assert not first["auto_accept"] and first["ambiguous"] and first["open_questions"] == ["set_code", "rarity"]
    assert first["best"]["set_code"] == "BBB-EN007" and first["best"]["confidence"] == 0.5
    assert {row["set_code"] for row in first["candidates"]} == {"AAA-EN001", "BBB-EN007"}
    assert [(row["set_code"], row["rarity"]) for row in scan_api.identify(jpeg())["candidates"]] == [
        ("AAA-EN001", "Common"), ("AAA-EN001", "Ultra Rare")], "the code is certain, only its rarities are asked"
    third = scan_api.identify(jpeg(), max_candidates=1)
    assert [row["set_code"] for row in third["candidates"]] == ["BBB-EN007"], "what does not exist is not offered"


def test_a_proposal_that_leaves_the_rarity_open_adds_no_candidate_without_one(engine):
    engine.answers = [seen(reason="rarity", rarity=value(None, options=("Common", "Ultra Rare")), open=("rarity",),
                           proposal=proposal("AAA-EN001", None))]
    rows = scan_api.identify(jpeg())["candidates"]
    assert [(row["set_code"], row["rarity"]) for row in rows] == [("AAA-EN001", "Common"), ("AAA-EN001", "Ultra Rare")]


def test_no_card_is_no_candidate(engine):
    engine.answers = [seen(reason="no_card", card_id=None, name=None, evidence=())]
    result = scan_api.identify(jpeg())
    assert (result["card_detected"], result["best"], result["candidates"], result["auto_accept"]) == (False, None, [], False)
    assert result["review_reason"] == "no_card"


def test_what_is_not_clear_has_to_be_said_when_adding(fake_api, engine):
    """An unclear edition or language is asked for, never entered as the usual one."""
    engine.answers = [seen(reason="first_edition", first_edition=value(True, "suggested"), language=value("DE", "suggested"),
                           open=("first_edition", "language"), proposal=proposal("AAA-EN001", "Ultra Rare"))]
    scan = fake_api.client.post("/api/v1/scan", content=jpeg(), headers={"Content-Type": "image/jpeg"})
    assert scan.status_code == 200, scan.text
    assert (scan.json()["first_edition"], scan.json()["language"]) == (None, None)
    path, body = f"/api/v1/scan/{scan.json()['scan_id']}/commit", {"collection": "main.json"}
    refused = fake_api.client.post(path, json=body)
    assert refused.status_code == 422 and refused.json()["detail"].startswith("language: the photo does not show it clearly")
    refused = fake_api.client.post(path, json={**body, "language": "EN"})
    assert refused.status_code == 422 and refused.json()["detail"].startswith("first_edition: the photo does not show it clearly")
    assert quantity(fake_api.pm) == 0
    added = fake_api.client.post(path, json={**body, "language": "EN", "first_edition": False})
    assert added.status_code == 201, added.text
    assert quantity(fake_api.pm) == 1


def test_a_photo_is_turned_and_its_colours_are_in_the_order_of_the_core(engine):
    picture = Image.new("RGB", (300, 200), (250, 0, 0))
    picture.paste((0, 0, 250), (0, 0, 60, 200))  # blue on the left
    out = io.BytesIO()
    picture.save(out, "PNG")
    engine.answers = [seen(), seen()]
    scan_api.identify(out.getvalue())
    scan_api.identify(out.getvalue(), rotation=90)
    straight, turned = engine.pictures
    assert straight.shape == (200, 300, 3) and tuple(straight[100, 10]) == (250, 0, 0) and tuple(straight[100, 200]) == (0, 0, 250)
    assert turned.shape == (300, 200, 3) and tuple(turned[10, 100]) == (250, 0, 0), "a quarter to the right: left is now at the top"


def test_outages_are_said_and_nothing_is_guessed(fake_api, engine):
    headers = {"Content-Type": "image/jpeg"}
    engine.answers = [EngineError("reader_preparing"), ReaderUnavailable("There is no text reader for this computer.")]
    busy = fake_api.client.post("/api/v1/scan", content=jpeg(), headers=headers)
    assert busy.status_code == 503 and busy.headers["retry-after"]
    missing = fake_api.client.post("/api/v1/scan", content=jpeg(), headers=headers)
    assert missing.status_code == 503 and "text reader" in missing.json()["detail"]


def test_missing_packages_are_named(fake_api, monkeypatch):
    monkeypatch.setattr(scan_api, "missing_modules", lambda: ["cv2"])
    state = fake_api.client.get("/api/v1/scan/status").json()
    assert state["available"] is False and state["missing"] == ["cv2"]
    refused = fake_api.client.post("/api/v1/scan", content=jpeg(), headers={"Content-Type": "image/jpeg"})
    assert refused.status_code == 503 and "cv2" in refused.json()["detail"]["message"]
    with pytest.raises(scan_api.ScannerUnavailable):
        scan_api.identify(jpeg())


def test_the_photo_scan_uses_the_engine_of_the_scan_page():
    """A second engine would be a second text reader."""
    from src.services.scanning import scan_session

    assert scan_api._core() is scan_session.core


def test_a_photo_after_an_update_is_read_with_the_new_catalog(engine):
    engine.answers = [seen(), seen(), seen()]
    scan_api.identify(jpeg())
    scan_api.identify(jpeg())
    assert ("catalog_changed",) not in engine.told
    engine.core._service._cards_cache = catalog()
    scan_api.identify(jpeg())
    assert engine.told.count(("catalog_changed",)) == 1


def test_a_real_answer_of_the_core_arrives_whole(monkeypatch, tmp_path):
    """Everything above uses a card made up here; this one comes from the recognition itself."""
    pytest.importorskip("cv2")
    from src.services.scanner.core.catalog import CoreCatalog
    from src.services.scanner.core.session import ScanSession
    from tests.test_scanner_core import LANTERN, ScriptedReader, photo, picture_of, record

    cards = {"en": [record(10000001, "Lantern Keeper Ondra", LANTERN, [("TSTA-EN001", "Super Rare"), ("TSTB-EN044", "Common")])]}
    reader, engine = ScriptedReader(), PhotoEngine()
    reader.show("Lantern Keeper Ondra", LANTERN, "TSTA-EN001")
    engine.read_picture = ScanSession(CoreCatalog(cards), reader, str(tmp_path)).read_picture
    core = ScanCore(SimpleNamespace(_cards_cache=cards), make_engine=lambda *_a, **_k: engine)
    monkeypatch.setattr(scan_api, "_core", lambda: core)
    out = io.BytesIO()
    Image.fromarray(photo(picture_of(10000001, tmp_path))).save(out, "PNG")
    result = scan_api.identify(out.getvalue())
    assert not result["auto_accept"] and result["open_questions"][0] == result["review_reason"] == "set_code"
    best = result["best"]
    assert (best["card_id"], best["set_code"], best["rarity"], best["confidence"]) == (10000001, "TSTA-EN001", "Super Rare", 1.0)
    assert result["language"] is None and "language" in result["open_questions"] and "artwork matches" in best["why"]


def test_a_copy_confirmed_by_a_person_comes_at_once_or_later():
    late, engine = [], PhotoEngine()

    def make(*_a, on_status=None, on_item=None):
        engine.on_item = on_item
        return engine

    core = ScanCore(SimpleNamespace(_cards_cache=catalog()), make_engine=make)
    assert core.confirm_copy("a") is None  # nothing was scanned yet
    engine.answers = [seen()]
    core.identify(np.zeros((9, 9, 3), "uint8"))
    core.on_item = late.append
    engine.on_item(seen("b", likely=("one", "two")))
    assert (late[0].id, late[0].likely) == ("b", ("one", "two"))
    for answer, expected in ((True, True), (None, None)):
        engine.confirm_copy = lambda _id, answer=answer: answer
        assert core.confirm_copy("a") is expected
    engine.confirm_copy = lambda item_id: seen(item_id, proposal="whole")
    assert core.confirm_copy("c").id == "c" and core.confirm_copy("c").proposal == "whole"
