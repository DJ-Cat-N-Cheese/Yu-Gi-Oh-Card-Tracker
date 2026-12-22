"""The recognition process: start, crash, idle stop, and what survives it. No models involved."""
import os
import time

import numpy as np
import pytest

pytest.importorskip("cv2")

from src.services.scanner.core.engine import EngineError, ScanEngine, slim
from src.services.scanner.core import network
from src.services.scanner.core.network import NetworkSetup, NetworkUnavailable, convert
from src.services.scanner.core.readers import ReaderUnavailable
from src.services.scanner.core.session import FrameMeta
from tests_support_scanner import crashing, network_crashes, network_download_fails, network_works, real, unavailable

PICTURE = np.zeros((300, 300), np.uint8)


@pytest.fixture
def engine(tmp_path):
    made = []

    def make(factory=crashing, cards=lambda: {"en": []}, **options):
        made.append(ScanEngine(cards, str(tmp_path), make_session=factory, **options))
        return made[-1]
    yield make
    for one in made:
        one.stop()


def pid(events):
    return int(events[0].item_id)


def alive(number):
    try:
        os.kill(number, 0)
        return True
    except ProcessLookupError:
        return False


def test_it_runs_elsewhere_starts_on_demand_and_reports_its_status(engine):
    seen = []
    scanner = engine(on_status=lambda status, message: seen.append(status))
    assert scanner.status == "stopped"
    child = pid(scanner.add_frame(PICTURE, FrameMeta("a")))
    assert child != os.getpid() and pid(scanner.add_frame(PICTURE, FrameMeta("b"))) == child
    scanner.stop()
    assert seen == ["starting", "ready", "stopped"] and not alive(child)


def test_a_crash_or_a_hang_costs_one_picture_and_no_memory(engine):
    scanner = engine(timeout=2.)
    first = pid(scanner.add_frame(PICTURE, FrameMeta("a")))
    for name in ("crash", "hang", "fail"):
        event = scanner.add_frame(PICTURE, FrameMeta(name))[0]
        assert (event.accepted, event.reason) == (False, "not_read")
    after = scanner.add_frame(PICTURE, FrameMeta("b"))
    assert pid(after) != first and not alive(first)
    assert after[0].reason == "2"                       # it still knows the picture from before


def test_an_engine_that_does_not_start_again_is_an_error(engine):
    calls = []

    def cards():
        calls.append(1)
        if len(calls) > 1:
            raise EngineError("engine_stopped", "no")
        return {"en": []}
    scanner = engine(cards=cards)
    scanner.add_frame(PICTURE, FrameMeta("a"))
    with pytest.raises(EngineError):
        scanner.add_frame(PICTURE, FrameMeta("crash"))


def test_a_failed_or_invalid_picture_keeps_the_process(engine):
    scanner = engine()
    child = pid(scanner.add_frame(PICTURE, FrameMeta("a")))
    assert scanner.add_frame(PICTURE, FrameMeta("fail"))[0].reason == "not_read"
    with pytest.raises(ValueError):
        scanner.add_frame(PICTURE, FrameMeta("invalid"))
    assert pid(scanner.add_frame(PICTURE, FrameMeta("b"))) == child


def test_it_stops_when_idle_and_goes_on_where_it_was(engine):
    scanner = engine(idle_seconds=.4)
    child = pid(scanner.add_frame(PICTURE, FrameMeta("a")))
    end = time.monotonic() + 10
    while scanner.status != "stopped" and time.monotonic() < end:
        time.sleep(.05)
    assert scanner.status == "stopped" and not alive(child)
    events = scanner.add_frame(PICTURE, FrameMeta("b"))
    assert events[0].reason == "2"                      # the counter kept in the session's memory


def test_a_missing_reader_is_reported_not_retried_in_a_loop(engine):
    scanner = engine(unavailable)
    with pytest.raises(ReaderUnavailable) as error:
        scanner.add_frame(PICTURE, FrameMeta("a"))
    assert (error.value.code, scanner.status, scanner.message) == ("reader_missing", "unavailable", "No reader here.")


def test_nothing_is_started_to_forget_something_unknown(engine):
    scanner = engine()
    scanner.forget("x")
    scanner.clear()
    assert scanner.status == "stopped"


def test_the_thread_limit_does_not_leak_into_the_server(engine, monkeypatch):
    monkeypatch.delenv("OMP_NUM_THREADS", raising=False)
    scanner = engine()
    assert scanner.add_frame(PICTURE, FrameMeta("threads"))[0].reason == "2"
    assert "OMP_NUM_THREADS" not in os.environ


def test_a_real_session_keeps_the_card_on_the_table_across_a_stop(engine, tmp_path):
    from test_scanner_core import LANTERN, photo, picture_of, record

    card = photo(picture_of(10000001, tmp_path))
    scanner = engine(real, cards=lambda: {"en": [record(10000001, "Lantern Keeper Ondra", LANTERN,
                                                         [("TSTA-EN001", "Super Rare")])]})
    scanner.add_frame(card, FrameMeta("a", placement="1"))
    first = [e.item for e in scanner.add_frame(card, FrameMeta("b", placement="1")) if e.type == "item"][-1]
    assert first.state == "ready"
    picture = scanner.picture(first.id)
    scanner.catalog_changed()
    again = scanner.add_frame(card, FrameMeta("c", placement="2", covered=.1))
    assert [(e.type, e.item_id) for e in again] == [("frame", first.id)]
    assert picture and scanner.picture(first.id) is not None
    assert scanner.add_frame(card, FrameMeta("b", placement="1"))[-1].item == first      # still answered only once


def test_after_a_restart_of_the_server_the_card_on_the_table_is_a_question(engine, tmp_path):
    from src.services.scanner.core.session import Known
    from test_scanner_core import LANTERN, photo, picture_of, record

    card = photo(picture_of(10000001, tmp_path))
    fresh = engine(real, cards=lambda: {"en": [record(10000001, "Lantern Keeper Ondra", LANTERN,
                                                       [("TSTA-EN001", "Super Rare")])]})
    fresh.remember([Known("before-the-restart", 10000001)])
    assert fresh.status == "stopped"
    shown = [e.item for name in "abc" for e in fresh.add_frame(card, FrameMeta(name, placement="1")) if e.item]
    assert shown and all(item.state != "ready" for item in shown)
    assert shown[-1].repeats == "before-the-restart"


def test_a_crash_while_a_card_lies_there_makes_no_second_card(engine, tmp_path):
    from test_scanner_core import LANTERN, photo, picture_of, record

    card = photo(picture_of(10000001, tmp_path))
    scanner = engine(real, cards=lambda: {"en": [record(10000001, "Lantern Keeper Ondra", LANTERN,
                                                         [("TSTA-EN001", "Super Rare")])]})
    first = [e.item for name in "ab" for e in scanner.add_frame(card, FrameMeta(name, placement="1")) if e.item][-1]
    os.kill(scanner._process.pid, 9)
    after = [e for name in "cd" for e in scanner.add_frame(card, FrameMeta(name, placement="1"))]
    assert first.state == "ready" and {e.type for e in after} == {"frame"} and {e.item_id for e in after} == {first.id}


def test_only_the_needed_catalogue_fields_are_sent():
    from test_scanner_core import record

    card = slim({"en": [record(1, "Lantern Keeper Ondra", "text", [("TSTA-EN001", "Common")])]})["en"][0]
    assert (card.card_sets[0].set_code, card.card_images[0].id) == ("TSTA-EN001", 1)
    assert not hasattr(card, "atk")


def wait_for(condition):
    end = time.monotonic() + 60         # a new process starts slowly on a busy computer
    while not condition() and time.monotonic() < end:
        time.sleep(.02)
    assert condition()


def test_the_network_is_prepared_beside_scanning_and_then_used(engine, tmp_path):
    folder, seen = str(tmp_path / "network"), []
    scanner = engine(network_dir=folder, network=NetworkSetup(folder, work=network_works),
                     on_status=lambda status, message: seen.append(scanner.details()["network"]["state"]))
    child = pid(scanner.add_frame(PICTURE, FrameMeta("a")))            # not held up
    assert scanner.reader == "stand-in"
    wait_for(lambda: scanner.network.state == "ready" and "ready" in seen)
    assert pid(scanner.add_frame(PICTURE, FrameMeta("b"))) == child
    assert scanner.details()["network"] == dict(state="ready", reason=None, source="test")


@pytest.mark.parametrize("work, reason", [(network_download_fails, "download_failed"), (network_crashes, "failed")])
def test_without_the_network_scanning_goes_on_and_the_status_says_why(engine, tmp_path, work, reason):
    folder = str(tmp_path / "network")
    scanner = engine(network_dir=folder, network=NetworkSetup(folder, work=work))
    child = pid(scanner.add_frame(PICTURE, FrameMeta("a")))
    wait_for(lambda: scanner.network.state == "missing")
    assert scanner.details()["network"]["reason"] == reason
    assert pid(scanner.add_frame(PICTURE, FrameMeta("b"))) == child
    scanner.network.found(False)
    assert scanner.network.state == "missing"                         # not again and again


def test_a_download_with_another_checksum_is_never_opened(tmp_path, monkeypatch):
    torch = pytest.importorskip("torch")
    data = pytest.importorskip("doctr.utils.data")
    wrong = tmp_path / "weights.pt"
    wrong.write_bytes(b"something else")
    monkeypatch.setattr(data, "download_from_url", lambda *a, **k: wrong)
    monkeypatch.setattr(torch, "load", lambda *a, **k: pytest.fail("opened"))
    with pytest.raises(NetworkUnavailable) as error:
        convert(str(tmp_path / "out"))
    assert error.value.reason == "checksum" and not (tmp_path / "out").exists()


def test_nothing_is_tried_without_the_packages(tmp_path, monkeypatch):
    monkeypatch.setattr(network.importlib.util, "find_spec", lambda name: None)
    with pytest.raises(NetworkUnavailable) as error:
        convert(str(tmp_path))
    assert error.value.reason == "not_installed"
