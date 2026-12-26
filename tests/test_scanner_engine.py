"""The recognition process: start, crash, idle stop, and what survives it. No models involved."""
import hashlib
import multiprocessing
import os
import sys
import threading
import time
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest

pytest.importorskip("cv2")

from src.services.scanner.core.engine import EngineError, ScanEngine, _Memory, _serve, slim
from src.services.scanner.core import network
from src.services.scanner.core import readers
from src.services.scanner.core.network import NetworkSetup, NetworkUnavailable, convert
from src.services.scanner.core.readers import ReaderUnavailable
from src.services.scanner.core.session import FrameMeta
from tests_support_scanner import asks, choosing, confirming, crashing, limited, mac_helpers, mac_reader, no_download, on_a_mac, memory_breaks, network_crashes, network_download_fails, network_works, reading, reading_soon, real, second_opinion, unavailable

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


def test_changed_limits_reach_every_process_and_have_bounds(engine):
    scanner = engine(limited)
    for wrong in ({"SLOW": 0.}, {"NUDGED": .5}, {"SLOW": 3., "MOST_PICTURES": 99}):
        with pytest.raises(ValueError):
            scanner.set_limits(wrong)
    scanner.set_limits({"SLOW": 3.})
    assert scanner.status == "stopped"
    assert scanner.add_frame(PICTURE, FrameMeta("a"))[0].item_id == "3.0 6"
    scanner.set_limits({"ENOUGH_PICTURES": 9})
    assert scanner.add_frame(PICTURE, FrameMeta("b"))[0].item_id == "3.0 9"
    scanner.stop()
    assert scanner.add_frame(PICTURE, FrameMeta("c"))[0].item_id == "3.0 9"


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
    assert not hasattr(card, "card_prices")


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


def test_the_network_is_prepared_also_if_the_priority_cannot_go_lower(monkeypatch):
    def refused(_step):
        raise PermissionError(1, "Operation not permitted")
    monkeypatch.setattr(network.os, "nice", refused, raising=False)
    sent, folders = [], []
    network._run(SimpleNamespace(send=sent.append), "folder", folders.append)
    assert sent == [None] and folders == ["folder"]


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


# -- the text helper: one at a time, ends with its engine, gets a rest -----------------------

def helpers(tmp_path):
    return [int(number) for number in (tmp_path / "started").read_text().split()]


def gone(number):
    wait_for(lambda: not alive(number))
    return True


@pytest.mark.parametrize("end", ["stop", "engine stuck"])
def test_the_text_helper_ends_with_its_engine(engine, tmp_path, end):
    scanner = engine(reading, timeout=1.)
    scanner.GRACE = .5
    scanner.add_frame(PICTURE, FrameMeta("a"))
    helper, = helpers(tmp_path)
    assert alive(helper)
    if end == "stop":
        scanner.stop()
    else:
        (tmp_path / "hang").touch()                     # it does not even notice that nobody listens any more
        assert scanner.add_frame(PICTURE, FrameMeta("stuck"))[0].reason == "not_read"
    assert gone(helper)


def test_the_text_helper_ends_when_the_server_ends(tmp_path):
    """Nobody is left then to clean up after the process: Python only sends it a signal."""
    pipe, theirs = multiprocessing.Pipe()
    child = multiprocessing.get_context("spawn").Process(
        target=_serve, args=(theirs, reading, {"en": []}, str(tmp_path), "", _Memory()), daemon=True)
    child.start()
    theirs.close()
    assert pipe.poll(60.) and pipe.recv()[0] == "ready"
    pipe.send((30., "add_frame", PICTURE, FrameMeta("a")))
    assert pipe.poll(60.) and pipe.recv()[0] == "ok"
    helper, = helpers(tmp_path)
    (tmp_path / "hang").touch()
    pipe.send((30., "add_frame", PICTURE, FrameMeta("stuck")))
    time.sleep(.5)
    child.terminate()
    child.join(20.)
    assert gone(helper)


def test_the_first_start_of_the_helper_is_never_interrupted(engine, tmp_path):
    """macOS prepares its models for every new helper from the beginning."""
    seen = []
    scanner = engine(reading, timeout=.5, on_status=lambda status, message: seen.append((status, message)))
    (tmp_path / "hang").touch()
    for name in "abcd":                                 # more than the failures that lead to a pause
        assert scanner.add_frame(PICTURE, FrameMeta(name))[0].reason == "not_read"
    assert (scanner.status, scanner.message) == ("starting", scanner.GETTING_READY)
    with pytest.raises(EngineError) as error:
        scanner.match_crop(PICTURE, 1)
    assert error.value.code == "reader_preparing"
    (tmp_path / "hang").unlink()
    wait_for(lambda: scanner.add_frame(PICTURE, FrameMeta("e"))[0].reason is None)
    assert len(helpers(tmp_path)) == 1 and seen[-1] == ("ready", None)
    assert "paused" not in [status for status, _ in seen]


def test_a_start_that_never_ends_is_an_outage_in_the_end(engine, tmp_path):
    scanner = engine(reading, timeout=1.5)              # the helper gets 4 seconds in this test
    (tmp_path / "hang").touch()
    for name in "abc":
        scanner.add_frame(PICTURE, FrameMeta(name))
    assert gone(helpers(tmp_path)[0])


def test_a_slow_picture_costs_the_helper_and_not_the_engine(engine, tmp_path):
    """Both sides wait equally long. Otherwise the engine is killed while its helper still works."""
    scanner = engine(reading, timeout=1.)
    scanner.add_frame(PICTURE, FrameMeta("a"))
    child = pid_of(scanner)
    (tmp_path / "hang").touch()
    assert scanner.add_frame(PICTURE, FrameMeta("b"))[0].reason == "not_read"
    assert pid_of(scanner) == child and gone(helpers(tmp_path)[0])


def test_the_helper_is_built_once_and_again_only_for_a_new_source(tmp_path, monkeypatch):
    from src.services.scanner.core import readers
    built = []

    def compiler(command, **options):
        built.append(command)
        with open(command[-1], "w") as file:
            file.write("program")
    monkeypatch.setattr(readers.subprocess, "run", compiler)
    first = readers.build_helper(str(tmp_path / "text_reader"))
    assert readers.build_helper(str(tmp_path / "text_reader")) == first and len(built) == 1
    monkeypatch.setattr(readers, "__file__", str(tmp_path / "readers.py"))
    (tmp_path / "text_reader.swift").write_text("// another version")
    second = readers.build_helper(str(tmp_path / "text_reader"))
    left = [str(p) for p in (tmp_path / "text_reader").rglob("*") if p.is_file()]
    assert second != first and left == [second]
    # macOS knows a program by its name and the one it was compiled with
    assert {os.path.basename(p) for p in (first, second, *(command[-1] for command in built))} == {"text_reader"}

    def broken(command, **options):
        raise readers.subprocess.CalledProcessError(1, command)
    monkeypatch.setattr(readers.subprocess, "run", broken)
    assert readers.build_helper(str(tmp_path / "other")) is None        # then the script is used


def pid_of(scanner):
    scanner._start()
    return scanner._process.pid


def test_after_three_failures_there_is_a_pause_that_is_said(engine, tmp_path):
    scanner = engine(reading, timeout=.5)
    scanner.PAUSE = 2.
    scanner.add_frame(PICTURE, FrameMeta("warm"))
    (tmp_path / "hang").touch()
    for name in "abc":
        assert scanner.add_frame(PICTURE, FrameMeta(name))[0].reason == "not_read"
    assert scanner.status == "paused" and "every minute" in scanner.message
    count = len(helpers(tmp_path))
    began = time.monotonic()
    assert [scanner.add_frame(PICTURE, FrameMeta(name))[0].reason for name in "defg"] == ["not_read"] * 4
    with pytest.raises(EngineError) as error:
        scanner.match_crop(PICTURE, 1)
    assert error.value.code == "reader_paused" and time.monotonic() - began < 1.
    assert len(helpers(tmp_path)) == count              # nothing was started for them
    (tmp_path / "hang").unlink()
    time.sleep(2.)
    assert scanner.add_frame(PICTURE, FrameMeta("h"))[0].reason is None
    assert (scanner.status, scanner.message) == ("ready", None)


def test_forgetting_never_waits_for_a_picture(engine, tmp_path):
    scanner = engine(reading, timeout=20.)
    scanner.add_frame(PICTURE, FrameMeta("a"))
    (tmp_path / "hang").touch()
    reading_one = threading.Thread(target=scanner.add_frame, args=(PICTURE, FrameMeta("b")))
    reading_one.start()
    time.sleep(.3)
    began = time.monotonic()
    scanner.forget("item-7", card_id=12)
    assert time.monotonic() - began < .1
    (tmp_path / "hang").unlink()
    reading_one.join(20.)
    assert scanner.add_frame(PICTURE, FrameMeta("c"))[0].item_id == "item-7:12"


@pytest.fixture
def busy(engine, tmp_path):
    """An engine with one card seen whose next picture hangs, and what became of that picture."""
    scanner, answers = engine(confirming, timeout=20.), []
    scanner.add_frame(PICTURE, FrameMeta("a"))

    def next_one():
        try:
            answers.append(scanner.add_frame(PICTURE, FrameMeta("b")))
        except EngineError as error:
            answers.append(error.code)
    (tmp_path / "hang").touch()
    reading_one = threading.Thread(target=next_one)
    reading_one.start()
    time.sleep(.5)
    yield scanner, reading_one, answers
    (tmp_path / "hang").unlink(missing_ok=True)
    reading_one.join(30.)


def test_stop_and_the_picture_of_an_item_do_not_wait_for_a_picture(busy, tmp_path):
    scanner, reading_one, answers = busy
    began = time.monotonic()
    assert scanner.picture("item-1") == "straight picture" and scanner.picture("unknown") is None
    child = scanner._process.pid
    scanner.stop()
    assert time.monotonic() - began < .5
    reading_one.join(5.)
    assert answers == ["engine_stopped"] and scanner.status == "stopped" and gone(child)
    (tmp_path / "hang").unlink()
    assert scanner.add_frame(PICTURE, FrameMeta("c"))[0].reason is None      # and it starts again when needed


def test_one_more_copy_is_accepted_while_a_picture_is_read(busy, tmp_path):
    scanner, reading_one, answers = busy
    scanner.TAP = .1
    assert scanner.confirm_copy("item-1") is True and scanner.confirm_copy("unknown") is None
    assert scanner.confirm_copy("item-1") is True                            # tapped twice, answered once
    (tmp_path / "hang").unlink()
    reading_one.join(20.)
    assert [event.item_id for event in answers[0] if event.type == "item"] == ["item-1"]
    assert scanner.confirm_copy("item-1").id == "item-1"                     # at once when nothing is in the way


@pytest.mark.parametrize("listening", [True, False])
def test_an_answer_does_not_wait_for_the_next_live_picture(engine, tmp_path, listening):
    """While an old scan or an uploaded photo is read. Without ``on_item`` the next live picture brings it."""
    told = []
    scanner = engine(confirming, timeout=20., on_item=told.append if listening else None)
    scanner.TAP = .1
    scanner.add_frame(PICTURE, FrameMeta("a"))
    (tmp_path / "hang").touch()
    upload = threading.Thread(target=scanner.read_picture, args=(PICTURE,))
    upload.start()
    time.sleep(.5)
    assert scanner.confirm_copy("item-1") is True
    (tmp_path / "hang").unlink()
    upload.join(20.)
    assert [item.id for item in told] == ["item-1"] * listening and not scanner._confirmed
    later = [event.item_id for event in scanner.add_frame(PICTURE, FrameMeta("b")) if event.type == "item"]
    assert later == ["item-1"] * (not listening)


def test_a_stop_while_the_catalogue_is_loaded_leaves_no_process(engine):
    loading, go_on = threading.Event(), threading.Event()

    def cards():
        loading.set()
        go_on.wait(20.)
        return {"en": []}
    scanner, answers = engine(cards=cards), []

    def first_picture():
        try:
            answers.append(scanner.add_frame(PICTURE, FrameMeta("a")))
        except EngineError as error:
            answers.append(error.code)
    picture = threading.Thread(target=first_picture)
    picture.start()
    assert loading.wait(20.)
    began = time.monotonic()
    scanner.stop()
    assert time.monotonic() - began < .5
    go_on.set()
    picture.join(20.)
    assert answers == ["engine_stopped"] and scanner._process is None and scanner.status == "stopped"
    assert scanner.add_frame(PICTURE, FrameMeta("b"))[0].accepted            # and it starts again when needed


@pytest.mark.parametrize("known", [("before", [1]), ("before", None), ("before", 99999999)])
def test_a_useless_id_in_the_memory_stops_nothing(engine, tmp_path, known):
    from src.services.scanner.core.session import Known
    from test_scanner_core import LANTERN, photo, picture_of, record

    card = photo(picture_of(10000001, tmp_path))
    scanner = engine(real, cards=lambda: {"en": [record(10000001, "Lantern Keeper Ondra", LANTERN,
                                                         [("TSTA-EN001", "Super Rare")])]})
    scanner.remember([Known(*known)])
    shown = [e.item for name in "ab" for e in scanner.add_frame(card, FrameMeta(name, placement="1")) if e.item]
    assert shown[-1].repeats == "before" and shown[-1].state == "needs_review"


def test_a_memory_that_cannot_be_opened_still_knows_the_cards(engine, tmp_path):
    from test_scanner_core import LANTERN, photo, picture_of, record

    card = photo(picture_of(10000001, tmp_path))
    scanner = engine(memory_breaks, cards=lambda: {"en": [record(10000001, "Lantern Keeper Ondra", LANTERN,
                                                                  [("TSTA-EN001", "Super Rare")])]})
    first = [e.item for n in "ab" for e in scanner.add_frame(card, FrameMeta(n, device="p", placement="1")) if e.item][-1]
    scanner.stop()
    after = scanner.add_frame(card, FrameMeta("c", device="p", placement="1"))
    assert first.state == "ready" and [(e.type, e.item_id) for e in after] == [("frame", first.id)]


def test_a_helper_that_refuses_pictures_at_first_is_kept_and_asked_again_later(engine, tmp_path):
    scanner = engine(reading_soon, timeout=2.)
    (tmp_path / "refuse").touch()
    began = time.monotonic()
    assert [scanner.add_frame(PICTURE, FrameMeta(name))[0].reason for name in "abcd"] == ["not_read"] * 4
    assert (scanner.status, scanner.message) == ("starting", scanner.GETTING_READY)
    (tmp_path / "refuse").unlink()
    wait_for(lambda: scanner.add_frame(PICTURE, FrameMeta("e"))[0].reason is None)
    assert time.monotonic() - began > .8 and len(helpers(tmp_path)) == 1 and scanner.status == "ready"


def test_a_helper_that_goes_on_refusing_is_an_outage(engine, tmp_path):
    scanner = engine(reading_soon, timeout=2.)
    (tmp_path / "refuse").touch()
    wait_for(lambda: scanner.add_frame(PICTURE, FrameMeta("a")) and scanner.status == "paused")


# -- the accurate reader of macOS fails: a simpler one helps out -------------------------------

@pytest.fixture
def mac(tmp_path):
    reader = mac_reader(str(tmp_path))
    yield reader
    reader.close()


def read(reader):
    found, = reader.read(PICTURE)
    return found.text, found.proof


def test_a_healthy_mac_uses_the_accurate_reader_from_the_first_picture(mac, tmp_path):
    mac.WAIT = 20.
    assert read(mac) == ("ACCURATE", True) and mac.state == "ready"
    assert not (tmp_path / "simple").exists()


@pytest.mark.parametrize("trouble", ["refuse", "hang"])
def test_a_refusing_or_hanging_helper_is_replaced_by_the_simple_one_until_it_recovers(mac, tmp_path, trouble):
    (tmp_path / trouble).touch()
    began = time.monotonic()
    assert read(mac) == ("SIMPLE", False) and mac.state == "simple"
    assert time.monotonic() - began < 6.
    began = time.monotonic()
    assert read(mac) == ("SIMPLE", False) and time.monotonic() - began < .5         # no more waiting
    if trouble == "refuse":                                                         # a new helper for every attempt
        wait_for(lambda: len((tmp_path / "accurate").read_text().split()) >= 3)
    (tmp_path / trouble).unlink()
    wait_for(lambda: read(mac) == ("ACCURATE", True))
    assert mac.state == "ready"
    assert all(gone(int(number)) for number in (tmp_path / "simple").read_text().split())      # nobody needs it now
    (tmp_path / "hang").touch()
    assert read(mac) == ("SIMPLE", False)                                           # and it comes back when needed


def test_a_helper_that_hangs_while_it_works_costs_no_picture(mac, tmp_path):
    mac.WAIT = 20.
    read(mac)
    (tmp_path / "hang").touch()
    assert read(mac) == ("SIMPLE", False) and mac.state == "simple"
    (tmp_path / "hang").unlink()
    wait_for(lambda: read(mac) == ("ACCURATE", True))


def test_no_helper_is_left_behind(mac, tmp_path):
    (tmp_path / "hang").touch()
    read(mac)
    mac.close()
    assert mac.state == "cold"
    for name in ("accurate", "simple"):
        assert all(gone(int(number)) for number in (tmp_path / name).read_text().split())


def test_the_page_is_told_and_old_scans_wait_for_the_better_reader(engine, tmp_path):
    (tmp_path / "refuse").touch()
    scanner = engine(on_a_mac)
    assert scanner.add_frame(PICTURE, FrameMeta("a"))[0].reason is None
    assert (scanner.status, scanner.message, scanner.details()["simple"]) == ("ready", scanner.SIMPLER["preparing"], True)
    assert scanner.details()["accurate"] == "preparing"
    with pytest.raises(EngineError) as error:
        scanner.match_crop(PICTURE, 1)
    assert error.value.code == "reader_simple"          # an outage for the job: it ends and goes on later
    (tmp_path / "refuse").unlink()
    wait_for(lambda: scanner.add_frame(PICTURE, FrameMeta("b")) and scanner.message is None)
    assert scanner.status == "ready" and not scanner.details()["simple"] and scanner.details()["accurate"] == "ready"
    assert scanner.match_crop(PICTURE, 1).state == "other_card"


def test_too_little_space_prepares_nothing_and_says_so(engine, mac, tmp_path, monkeypatch):
    space = [readers.SPACE_GB - 1.]
    monkeypatch.setattr(readers, "free_space_gb", lambda folder: space[0])
    began = time.monotonic()
    assert read(mac) == ("SIMPLE", False) and mac.accurate == "space"
    time.sleep(.5)
    assert not (tmp_path / "accurate").exists() and time.monotonic() - began < 6.
    space[0] = readers.SPACE_GB + 1.                    # room was made: it goes on by itself, without a long pause
    wait_for(lambda: read(mac) == ("ACCURATE", True))
    assert mac.accurate == "ready"


@pytest.mark.parametrize("free, checked, starts", [(readers.KEPT_GB + 1., True, 1), (readers.KEPT_GB + 1., False, 0),
                                                   (readers.KEPT_GB - 1., True, 0)])
def test_with_little_space_only_a_checked_preparation_is_started_and_once(mac, tmp_path, monkeypatch, free, checked, starts):
    if checked:
        (tmp_path / "own" / "prepared").mkdir(parents=True)
        (tmp_path / "own" / "prepared" / "checked").touch()
    (tmp_path / "refuse").touch()
    monkeypatch.setattr(readers, "free_space_gb", lambda folder: free)
    read(mac)
    if starts:
        wait_for(lambda: (tmp_path / "accurate").exists() and mac.accurate == "space")
    time.sleep(.6)
    assert mac.accurate == "space" and mac._best.first_timeout <= (readers.KEPT_SECONDS if starts else 8.)
    assert len((tmp_path / "accurate").read_text().split() if starts else []) == starts
    assert starts or not (tmp_path / "accurate").exists()


def test_a_faulty_preparation_is_never_used_and_replaced_in_its_own_folder_only(mac, tmp_path):
    (tmp_path / "faulty").touch()
    (tmp_path / "own").mkdir()
    (tmp_path / "own" / "of the user").touch()
    mac.PAUSES = (0., 1.)
    assert read(mac) == ("SIMPLE", False)
    wait_for(lambda: mac.accurate == "faulty")
    assert read(mac) == ("SIMPLE", False) and not (tmp_path / "own" / "prepared").exists()
    (tmp_path / "faulty").unlink()                      # without discarding, the next helper would find it again
    wait_for(lambda: read(mac) == ("ACCURATE", True))
    assert (tmp_path / "own" / "of the user").exists() and (tmp_path / "own" / "prepared" / "checked").exists()
    assert set((tmp_path / "home").read_text().split("\n")) == {str(tmp_path / "own" / "prepared"), ""}


def test_every_start_is_checked_and_faults_in_a_row_are_not_repeated_at_once(mac, tmp_path):
    mac.WAIT, mac.PAUSES = 20., (0., .05)
    assert read(mac) == ("ACCURATE", True)
    mac.close()
    (tmp_path / "own" / "prepared" / "prepared for it").write_text("faulty")
    (tmp_path / "faulty").touch()
    mac.WAIT = 1.
    starts = len((tmp_path / "accurate").read_text().split())
    assert read(mac) == ("SIMPLE", False)
    wait_for(lambda: len((tmp_path / "accurate").read_text().split()) == starts + mac.MOST_FAULTY)
    time.sleep(.6)
    assert len((tmp_path / "accurate").read_text().split()) == starts + mac.MOST_FAULTY and mac.accurate == "faulty"


def test_without_a_folder_of_its_own_nothing_is_discarded(tmp_path):
    (tmp_path / "faulty").touch()
    reader = mac_reader(str(tmp_path))
    reader._best.home = ""
    try:
        read(reader)
        wait_for(lambda: not reader._preparing.is_alive())
        assert reader.accurate == "faulty" and (tmp_path / "prepared for it").exists()
    finally:
        reader.close()


def test_the_drawn_picture_shows_missing_lines_but_forgives_single_letters():
    lines = [readers.Line(text, 1., (0,) * 8) for text in readers._drawn()[1]]
    assert readers.is_sound(lines) and not readers.is_sound(lines[:-1]) and not readers.is_sound(lines[1:])
    assert readers.is_sound([replace(one, text=one.text.replace("only to", "onlyto").replace("ONLY", "0NLY")) for one in lines])
    assert max(map(len, readers._drawn()[1])) > 60      # those a faulty preparation left out were long


def test_the_page_learns_the_reason_in_one_word_and_a_sentence(engine, monkeypatch):
    scanner = engine(on_a_mac)
    for word, part in (("space", f"More accurate reading needs {readers.SPACE_GB} GB of free disk space"),
                       ("preparing", "being prepared"), ("faulty", "does not work properly")):
        scanner._reader_is(("simple", word, False, None))
        assert part in scanner._hint() and scanner.details()["accurate"] == word
    scanner._reader_is(("ready", "ready", False, None))
    assert scanner._hint() is None and scanner.details()["needs_gb"] == readers.SPACE_GB


# -- docTR as the second reader ------------------------------------------------------------------

def test_doctr_is_loaded_only_with_enough_free_memory(mac, monkeypatch):
    loads, free = [], [readers.DOCTR_MEMORY_GB - 1.]
    doctr = readers.DoctrReader(lambda: loads.append(1) or (lambda pictures: SimpleNamespace(pages=[SimpleNamespace(blocks=[])])))
    mac._others.append(doctr)
    mac.MEMORY_AGAIN = 0.
    monkeypatch.setattr(readers, "available_memory_gb", lambda: free[0])
    monkeypatch.setattr(mac, "_prepare_best", lambda: None)
    assert mac.second is None                           # nobody needs it before the first picture
    read(mac)
    assert mac.second is None
    free[0] = None                                      # not known
    assert mac.second is None
    free[0] = readers.DOCTR_MEMORY_GB + 1.
    assert mac.second is doctr and not loads            # asking alone loads nothing
    doctr.read(PICTURE)
    free[0] = 0.
    assert mac.second is doctr and loads == [1]         # what is loaded already needs no more
    mac._ready.set()
    assert mac.second is None
    mac._best = SimpleNamespace(read=lambda gray: [readers.Line("ACCURATE", 1., (0,) * 8)], close=lambda: None, _process=None)
    read(mac)
    assert doctr.state == "cold"                        # its memory is given back


def test_without_the_memory_only_the_fast_level_is_asked(mac, tmp_path, monkeypatch):
    loads = []
    mac._others.append(readers.DoctrReader(lambda: loads.append(1) or (lambda pictures: SimpleNamespace(pages=[SimpleNamespace(blocks=[])]))))
    monkeypatch.setattr(readers, "available_memory_gb", lambda: 1.)
    monkeypatch.setattr(mac, "_prepare_best", lambda: None)
    (tmp_path / "hang all").touch()
    with pytest.raises(TimeoutError):
        mac.read(PICTURE)
    assert not loads


def test_free_memory_is_read_from_the_system(monkeypatch):
    said = ("Mach Virtual Memory Statistics: (page size of 16384 bytes)\nPages free:   100000.\nPages active:  900000.\n"
            "Pages inactive:  200000.\nPages speculative:  50000.\n")
    monkeypatch.setattr(readers.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=said))
    assert readers.available_memory_gb() == pytest.approx(5.7344)
    monkeypatch.setattr(readers.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout="something else"))
    assert readers.available_memory_gb() is None


def test_what_the_second_reader_found_reaches_the_page_without_another_picture(engine):
    came = []
    scanner = engine(second_opinion, on_item=came.append)
    scanner.COLLECT = .05
    scanner.add_frame(PICTURE, FrameMeta("a"))
    wait_for(lambda: came)
    time.sleep(.3)
    assert [item.id for item in came] == ["item-1"] and scanner._collector is None      # and then nothing is asked


def test_without_a_page_that_listens_it_comes_with_the_next_picture(engine):
    scanner = engine(second_opinion)
    scanner.COLLECT = .05
    scanner.add_frame(PICTURE, FrameMeta("a"))
    wait_for(lambda: scanner._late)
    assert "item-1" in [event.item.id for event in scanner.add_frame(PICTURE, FrameMeta("b")) if event.item]


def test_questions_come_out_at_once_and_an_answer_brings_the_item(engine):
    came, questions = [], []
    scanner = engine(asks, on_item=came.append, on_question=questions.append)
    scanner.take_help("too early")                          # starts nothing
    assert scanner.status == "stopped"
    scanner.add_frame(PICTURE, FrameMeta("a"))
    assert questions == []                                  # nobody answers
    scanner.use_helper(True)
    scanner.add_frame(PICTURE, FrameMeta("b"))
    scanner.take_help("item-1")
    scanner.take_help("")
    assert questions == ["asks b"] and [item.id for item in came] == ["item-1"]
    scanner.stop()
    scanner.add_frame(PICTURE, FrameMeta("c"))              # another process knows it, too
    scanner.use_helper(False)
    scanner.add_frame(PICTURE, FrameMeta("d"))
    assert questions == ["asks b", "asks c"]


def test_the_makers_release_page_helps_when_docTRs_address_does_not_answer(tmp_path, monkeypatch):
    asked, content, down = [], [b"weights"], ["static"]

    def download_from_url(address, cache_subdir):
        asked.append(address)
        if any(part in address for part in down):
            raise OSError("no route")
        (tmp_path / "file").write_bytes(content[0])
        return tmp_path / "file"
    for name in ("doctr", "doctr.utils"):
        monkeypatch.setitem(sys.modules, name, SimpleNamespace())
    monkeypatch.setitem(sys.modules, "doctr.utils.data", SimpleNamespace(download_from_url=download_from_url))
    monkeypatch.setitem(network._WEIGHTS, "net", hashlib.sha256(b"weights").hexdigest())
    first = "https://static.example/models?id=v0.7.0/net-1234.pt&src=0"
    assert network.weights("net", first) == str(tmp_path / "file")
    assert asked == [first, "https://github.com/mindee/doctr/releases/download/v0.7.0/net-1234.pt"]
    down.append("github")
    with pytest.raises(NetworkUnavailable) as error:
        network.weights("net", first)
    assert error.value.reason == "download_failed"
    down.clear()
    content[0] = b"something else"
    with pytest.raises(NetworkUnavailable) as error:
        network.weights("net", first)
    assert error.value.reason == "checksum"


def test_a_failed_download_is_named_and_tried_again_by_itself(engine):
    scanner = engine(no_download, timeout=5.)
    scanner.PAUSE = .3
    wait_for(lambda: scanner.add_frame(PICTURE, FrameMeta("a")) and scanner.status == "paused")
    assert scanner.message == scanner.NO_DOWNLOAD and scanner.details()["reader_reason"] == "download_failed"
    wait_for(lambda: scanner.add_frame(PICTURE, FrameMeta("b")) and scanner.status == "ready")
    assert scanner.message is None and scanner.details()["reader_reason"] is None
    scanner._reader_is(("replaced", None, False, "download_failed"))
    assert "could not be downloaded" in scanner._hint()


def test_when_no_reader_answers_it_is_an_outage(engine, tmp_path):
    (tmp_path / "refuse").touch()
    (tmp_path / "hang all").touch()
    scanner = engine(on_a_mac, timeout=3.)
    for name in "abcd":
        scanner.add_frame(PICTURE, FrameMeta(name))
    assert scanner.status == "paused"


@pytest.mark.skipif(sys.platform != "darwin", reason="only a Mac prepares its reader early")
def test_text_recognition_gets_ready_before_the_first_card(engine, tmp_path):
    scanner = engine(reading_soon, timeout=.5)
    scanner.PREPARE_AGAIN = .1
    (tmp_path / "hang").touch()
    began = time.monotonic()
    scanner.prepare()
    assert time.monotonic() - began < .1
    wait_for(lambda: (tmp_path / "started").exists())
    assert scanner.message == scanner.GETTING_READY
    (tmp_path / "hang").unlink()
    wait_for(lambda: scanner.status == "ready")
    assert len(helpers(tmp_path)) == 1


def test_elsewhere_nothing_is_loaded_before_scanning(engine, monkeypatch):
    scanner = engine(reading)
    monkeypatch.setattr(scanner, "_prepare", lambda: pytest.fail("loaded"))
    monkeypatch.setattr(sys, "platform", "linux")
    scanner.prepare()
    assert scanner.status == "stopped" and not [t for t in threading.enumerate() if t.name == "scanner-prepare"]


@pytest.mark.skipif(sys.platform != "darwin", reason="only a Mac prepares its reader early")
def test_preparing_without_a_reader_says_so_and_does_no_harm(engine):
    scanner = engine(unavailable)
    scanner.prepare()
    wait_for(lambda: scanner.status == "unavailable")
    assert scanner.message == "No reader here."


@pytest.fixture
def on_mac(monkeypatch, tmp_path):
    monkeypatch.setattr(readers.AppleVisionReader, "command", mac_helpers(str(tmp_path)))
    monkeypatch.setattr(readers.DoctrReader, "installed", staticmethod(lambda: False))


def seen(scanner, name):
    return scanner.add_frame(PICTURE, FrameMeta(name))[0].item_id


def test_a_person_can_choose_the_text_reader(engine, on_mac, tmp_path):
    scanner = engine(choosing)
    assert scanner.readers() == ("accurate", "fast") and scanner.status == "stopped"
    assert not (tmp_path / "accurate").exists()                     # asking starts nothing
    assert seen(scanner, "a") == "ACCURATE"
    scanner.set_reader("fast")
    assert seen(scanner, "b") == "SIMPLE"
    assert scanner.message is None and scanner.details()["simple"] and scanner.details()["chosen"] == "fast"
    with pytest.raises(EngineError) as error:                       # not settled by a weaker reader, chosen or not
        scanner.match_crop(PICTURE, 1)
    assert error.value.code == "reader_simple"
    scanner.stop()
    assert seen(scanner, "c") == "SIMPLE"                           # also after the process ended
    scanner.set_reader(None)
    assert seen(scanner, "d") == "ACCURATE" and not scanner.details()["simple"]
    with pytest.raises(ValueError):
        scanner.set_reader("doctr")                                 # not installed here
    assert seen(scanner, "e") == "ACCURATE"


def test_automatic_takes_over_while_the_chosen_reader_does_not_answer(engine, on_mac, tmp_path, monkeypatch):
    scanner = engine(choosing)
    scanner.set_reader("fast")
    (tmp_path / "break fast").touch()
    assert seen(scanner, "a") == "ACCURATE"
    assert (scanner.status, scanner.message) == ("ready", scanner.REPLACED)
    (tmp_path / "break fast").unlink()
    wait_for(lambda: seen(scanner, "b") == "SIMPLE")
    assert scanner.message is None
    assert all(gone(int(number)) for number in (tmp_path / "accurate").read_text().split())


def test_the_lab_sees_what_each_reader_reads_and_changes_nothing(engine, on_mac, tmp_path):
    scanner = engine(choosing)
    assert seen(scanner, "a") == "ACCURATE"
    scanner.LIVE = 0.
    found = scanner.read_with_each(PICTURE)
    assert [(one["reader"], one["lines"], one["error"]) for one in found] == [
        ("accurate", [{"text": "ACCURATE", "confidence": 1.0}], None), ("fast", [{"text": "SIMPLE", "confidence": 1.0}], None)]
    assert len((tmp_path / "accurate").read_text().split()) == 1    # the helper in use, no second one
    assert all(gone(int(number)) for number in (tmp_path / "simple").read_text().split())
    assert seen(scanner, "b") == "ACCURATE" and not scanner.details()["simple"]


def test_the_lab_names_what_cannot_be_read_now(mac, tmp_path, monkeypatch):
    monkeypatch.setattr(readers, "available_readers", lambda: ("accurate", "doctr"))
    (tmp_path / "refuse").touch()
    read(mac)
    before = (tmp_path / "accurate").read_text()
    accurate, doctr = readers.read_with_each(PICTURE, mac)
    assert "not ready" in accurate["error"] and "memory" in doctr["error"] and not accurate["lines"] + doctr["lines"]
    assert (tmp_path / "accurate").read_text() == before


def test_a_failure_in_the_lab_costs_the_next_picture_nothing(mac, tmp_path, monkeypatch):
    monkeypatch.setattr(readers, "available_readers", lambda: ("accurate",))
    mac.WAIT = 20.
    read(mac)
    (tmp_path / "hang").touch()
    assert readers.read_with_each(PICTURE, mac)[0]["error"]
    mac.WAIT = 1.
    began = time.monotonic()
    assert read(mac) == ("SIMPLE", False) and time.monotonic() - began < 6.


def test_doctr_in_use_is_not_loaded_twice(monkeypatch):
    monkeypatch.setattr(readers, "available_readers", lambda: ("doctr",))
    loads = []

    def load():
        loads.append(1)
        line = SimpleNamespace(words=[SimpleNamespace(value="Kuriboh", confidence=.9)], geometry=((0, 0), (1, 1)))
        return lambda pictures: SimpleNamespace(pages=[SimpleNamespace(blocks=[SimpleNamespace(lines=[line])])])
    chosen = readers.ChosenReader(readers.DoctrReader(load), lambda: pytest.fail("the automatic choice is not needed"))
    assert chosen.read(PICTURE)[0].text == "Kuriboh" and (chosen.name, chosen.state) == ("doctr", "chosen")
    found = readers.read_with_each(PICTURE, chosen)
    assert (found[0]["lines"], found[0]["error"], loads) == ([{"text": "Kuriboh", "confidence": .9}], None, [1])


def test_the_lab_does_not_hold_up_a_running_scan_session(engine, on_mac, tmp_path):
    scanner = engine(choosing)
    seen(scanner, "a")
    found = scanner.read_with_each(PICTURE)
    assert [(one["reader"], one["lines"], one["error"]) for one in found] == [
        ("accurate", [], scanner.SCANNING), ("fast", [], scanner.SCANNING)]
    assert not (tmp_path / "simple").exists()


class Answers:
    """A reader whose answers are given in advance. An exception is raised."""
    name, state = "stand-in", "cold"

    def __init__(self, *answers):
        self.answers, self.closed = list(answers), 0

    def read(self, gray):
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def close(self):
        self.closed += 1


def test_a_chosen_reader_that_failed_is_asked_again_only_after_a_pause():
    chosen, automatic = Answers(TimeoutError(), ["chosen"], ["chosen"]), Answers(*[["automatic"]] * 3)
    reader = readers.ChosenReader(chosen, lambda: automatic)
    assert [reader.read(PICTURE) for _ in range(3)] == [["automatic"]] * 3 and len(chosen.answers) == 2
    assert reader.state == "replaced"
    chosen.state = "ready"                                  # docTR has finished loading: no need to wait
    assert reader.read(PICTURE) == ["chosen"] and automatic.closed == 1
    chosen.state, reader._ask_after = "cold", 0.            # the pause is over
    assert reader.read(PICTURE) == ["chosen"] and reader.state == "chosen"


def test_when_the_automatic_choice_fails_too_the_next_picture_asks_both():
    reader = readers.ChosenReader(Answers(TimeoutError(), ["chosen"]), lambda: Answers(TimeoutError()))
    with pytest.raises(TimeoutError):
        reader.read(PICTURE)
    assert reader.read(PICTURE) == ["chosen"]
