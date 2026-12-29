"""The scanner for every account (multi-user): a scan session per account, one engine lent to one at a time
(src/services/scan_lending.py)."""

import json
import time
from types import SimpleNamespace

import pytest

from src.services import scanning
from src.services.scan_core import CoreUnavailable, ScanCore
from src.services.scan_lending import IN_USE, ScannerPool
from src.services.scan_session import ScanSession
from tests.scan_helpers import FakeEngine, Meta, catalog, jpeg, seen, shows, value
from tests.test_user_isolation import CARDS, two  # noqa: F401  (fixture)
from tests.web_helpers import WEB, server  # noqa: F401  (fixture)

API = "/api/v1"


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _pool(clock):
    engine = FakeEngine()
    core = ScanCore(SimpleNamespace(_cards_cache=catalog()), make_engine=lambda *_a, **_k: engine)
    core._meta_type = lambda: Meta  # type: ignore[method-assign]
    return ScannerPool(core, idle_seconds=20, slice_seconds=120, clock=clock), engine


def _session(pool, folder, account):
    return ScanSession(str(folder / account / "scans"), str(folder / account / "frames"), core=pool.lent(account), start_worker=False)


# Each picture another card: the scan session joins the same card read twice in a row into one line.
_CARDS = {1: dict(card_id=1, name="Test Dragon", image_id=1, set_code=value("AAA-EN001"), rarity=value("Ultra Rare")),
          2: dict(card_id=2, name="Test Trap", image_id=2, set_code=value("AAA-EN002"), rarity=value("Common")),
          3: dict(card_id=3, name="Test Twins", image_id=3, set_code=value("CCC-EN003"), rarity=value("Common"))}


def _answer_by_picture(meta):
    number = int("".join(ch for ch in meta.capture_id if ch.isdigit()) or 0)
    which = 3 if meta.capture_id.startswith("b") else 1 + number % 2
    return shows(seen(f"card-{meta.capture_id}", **_CARDS[which]))


def test_two_accounts_scan_at_once_each_into_its_own_session(tmp_path):
    clock = Clock()
    pool, engine = _pool(clock)
    alex, bea = _session(pool, tmp_path, "alex"), _session(pool, tmp_path, "bea")
    engine.answers = [_answer_by_picture] * 4
    alex.submit("a1", jpeg(1), {}, "phone-a")
    assert alex.step()  # alex reads: alex holds the engine
    bea.submit("b1", jpeg(2), {}, "phone-b")
    bea.step()  # bea's picture is not read: the engine is alex's
    assert bea.state.captures["b1"].state == "waiting" and "card-b1" not in bea.state.items
    assert pool.state_for("bea") == {"holds": False, "in_use": True, "before": 0}
    assert "another account" in bea.core.status()["message"]
    # The holder reads on; the other's pictures wait in the other's queue only.
    alex.submit("a2", jpeg(3), {}, "phone-a")
    while alex.step():
        pass
    assert set(alex.state.items) == {"card-a1", "card-a2"}
    # Alex has read nothing for the idle time: the engine passes to bea, forgets alex's table and learns bea's.
    clock.now += 21
    told_before = len(engine.told)
    bea._blocked_until = 0
    while bea.step():
        pass
    assert set(bea.state.items) == {"card-b1"} and set(alex.state.items) == {"card-a1", "card-a2"}
    assert [command[0] for command in engine.told[told_before:]][:2] == ["clear", "remember"]
    assert pool.holder == "bea"
    # Alex now waits; nothing of bea's reaches alex.
    alex.submit("a3", jpeg(4), {}, "phone-a")
    alex.step()
    assert alex.state.captures["a3"].state == "waiting" and "card-b1" not in alex.state.items


def test_one_account_cannot_keep_the_engine_while_another_waits(tmp_path):
    clock = Clock()
    pool, engine = _pool(clock)
    engine.answers = [_answer_by_picture] * 50
    alex, bea = _session(pool, tmp_path, "alex"), _session(pool, tmp_path, "bea")
    bea.submit("b1", jpeg(2), {}, "phone-b")
    for n in range(10):  # alex reads without a pause
        alex.submit(f"a{n}", jpeg(n), {}, "phone-a")
        alex._blocked_until = 0
        alex.step()
        if n == 0:
            bea.step()  # bea asks once alex holds it: bea waits
        clock.now += 15
        bea._blocked_until = 0
        bea.step()
    assert "card-b1" in bea.state.items  # after the time slice bea got its turn although alex never paused


def test_commands_of_an_account_that_does_not_hold_the_engine_change_nothing_in_it(tmp_path):
    clock = Clock()
    pool, engine = _pool(clock)
    engine.answers = [_answer_by_picture]
    alex, bea = _session(pool, tmp_path, "alex"), _session(pool, tmp_path, "bea")
    alex.submit("a1", jpeg(1), {}, "phone-a")
    alex.step()
    told = list(engine.told)
    bea.core.clear()
    bea.core.done_with("card-a1")
    assert bea.core.picture("card-a1") is None and bea.core.confirm_copy("card-a1") is None
    assert engine.told == told  # alex's table is untouched
    with pytest.raises(CoreUnavailable) as refused:
        bea.core.read(jpeg(2), {"capture_id": "b1"})
    assert refused.value.code == IN_USE


def test_a_waiting_account_that_gave_up_does_not_block_the_line(tmp_path):
    clock = Clock()
    pool, _engine = _pool(clock)
    assert pool.take("alex")
    assert not pool.take("bea") and not pool.take("cleo")
    clock.now += 60  # bea and cleo stopped asking, alex is idle
    assert pool.take("dan")


# ---------------------------------------------------------------------------------------------- through the API
@pytest.fixture
def scanner(two, monkeypatch):  # noqa: F811
    engine = FakeEngine()
    core = scanning.scanner_pool.core
    monkeypatch.setattr(core, "_make_engine", lambda *_a, **_k: engine)
    monkeypatch.setattr(core, "_engine", None)
    monkeypatch.setattr(core, "_meta_type", lambda: Meta)
    monkeypatch.setattr(scanning.ygo_service, "_cards_cache", catalog())
    monkeypatch.setattr(scanning.scanner_pool, "_holder", None)
    monkeypatch.setattr(scanning.scanner_pool, "_idle", 0.0)  # in this test the engine passes at once when idle
    engine.answers = [_answer_by_picture] * 20
    yield two, engine
    for session in list(__import__("src.core.user_scope", fromlist=["x"]).instances_of(scanning.scan_session).values()):
        session.stop()


def _send(client, capture_id):
    return client.post(f"{API}/scan/captures", files={"frame": ("f.jpg", jpeg(len(capture_id)), "image/jpeg")},
                       data={"meta": json.dumps({"capture_id": capture_id, "device_id": "phone"})}, headers=WEB)


def _read(client, capture_id, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        found = client.get(f"{API}/scan/captures/{capture_id}", headers=WEB)
        if found.status_code == 200 and found.json().get("item_id"):
            return found.json()
        time.sleep(0.05)
    raise AssertionError(f"{capture_id} was not read: {found.status_code} {found.text[:200]}")


def test_two_users_scan_into_their_own_collections_through_the_api(scanner):
    (admin, alex, _alex_id), engine = scanner
    for client, name in ((admin, "Admin Binder"), (alex, "Alex Binder")):
        assert client.post(f"{API}/collections", json={"name": name}, headers=WEB).status_code == 201
        assert client.patch(f"{API}/scan/session?device_id=phone", json={"collection": f"{name}.json"}, headers=WEB).status_code == 200
    assert _send(admin, "adm1").status_code == 202 and _send(alex, "alx1").status_code == 202
    assert _read(admin, "adm1")["item_id"] == "card-adm1" and _read(alex, "alx1")["item_id"] == "card-alx1"
    # Each sees only its own cards, pictures and captures; asking for the other's answers as for one that never was.
    mine = {item["id"] for item in alex.get(f"{API}/scan/items", headers=WEB).json()["items"]}
    assert mine == {"card-alx1"}
    for path in ("/scan/captures/adm1", "/scan/captures/adm1/picture", "/scan/items/card-adm1/frame", "/review/items/card-adm1"):
        theirs, never = alex.get(API + path, headers=WEB), alex.get(API + path.replace("adm1", "nope1"), headers=WEB)
        assert theirs.status_code == never.status_code and theirs.status_code >= 400, path
    # Each saves into its own collection.
    for client, item, name in ((admin, "card-adm1", "Admin Binder"), (alex, "card-alx1", "Alex Binder")):
        revision = client.get(f"{API}/scan/items", headers=WEB).json()["items"][0]["revision"]
        saved = client.post(f"{API}/scan/session/commit", json={"items": [{"id": item, "revision": revision}]}, headers=WEB)
        assert saved.status_code == 200 and saved.json()["cards"] == 1, saved.text
        copies = client.get(f"{API}/collections/{name}.json", headers=WEB).json()
        assert json.dumps(copies).count("AAA-EN002") >= 1  # the card of its picture (_answer_by_picture: a "1" is the trap)
    assert alex.get(f"{API}/collections/Admin Binder.json", headers=WEB).status_code == 404


def test_users_may_scan_but_not_use_the_scan_lab_or_switch_the_second_look(scanner):
    (_admin, alex, _alex_id), _engine = scanner
    assert alex.get(f"{API}/scan/session", headers=WEB).status_code == 200
    assert alex.get(f"{API}/scan/lab", headers=WEB).status_code == 403
    assert alex.patch(f"{API}/scan/session", json={"second_look": True}, headers=WEB).status_code == 403
    assert alex.delete(f"{API}/scan/second-look", headers=WEB).status_code == 403


def test_the_engine_calling_back_while_a_request_holds_the_session_never_deadlocks(tmp_path):
    """The engine calls back into the session (which takes its lock) while it reads; a request that holds the session's lock
    meanwhile asks for the scanner's state. Holding the pool's lock around the engine made each wait for the other."""
    import threading

    clock = Clock()
    pool, engine = _pool(clock)
    alex = _session(pool, tmp_path, "alex")
    asked = threading.Event()
    finished = []

    def request():  # a request: the session's lock, then the scanner's state
        with alex.lock:
            asked.set()
            time.sleep(0.2)
            finished.append(alex.core.status()["status"])

    def answer(meta):  # the engine, while reading: a request is under way, then a call back into the session
        thread = threading.Thread(target=request, daemon=True)
        thread.start()
        asked.wait(2)
        with alex.lock:
            pass
        thread.join(2)
        return shows(seen(f"card-{meta.capture_id}"))

    engine.answers = [answer]
    alex.submit("a1", jpeg(1), {}, "phone-a")
    reader = threading.Thread(target=alex.step, daemon=True)
    reader.start()
    reader.join(10)
    assert not reader.is_alive(), "the reading waits for the request, which waits for the reading"
    assert finished and "card-a1" in alex.state.items


def test_the_scan_session_answers_where_the_scanners_packages_are_missing(monkeypatch):
    """The core's package is there, its packages (OpenCV) are not: no text reader to choose, never an error."""
    from src.services import scan_core

    def missing():
        raise ModuleNotFoundError("No module named 'cv2'")

    monkeypatch.setattr(scan_core, "installed", lambda: True)
    monkeypatch.setattr(scan_core, "_engine_type", missing)
    assert ScanCore(SimpleNamespace(_cards_cache={})).readers() == []


def test_the_lent_engine_answers_everything_the_engine_answers():
    """A scan session talks to a LentCore as to the engine itself: a method the engine gains must be lent as well."""
    from src.services.scan_core import ScanCore
    from src.services.scan_lending import LentCore

    public = {name for name in vars(ScanCore) if not name.startswith("_") and callable(getattr(ScanCore, name))}
    assert public - set(dir(LentCore)) == set()
