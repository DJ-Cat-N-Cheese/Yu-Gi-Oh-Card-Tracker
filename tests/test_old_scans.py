"""The job that matches saved card pictures to their printing. Invented cards, a stand-in engine."""
import os
from types import SimpleNamespace

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from src.services.scanner import old_scans
from src.services.scanner.core.crop import CropMatch
from src.services.scanner.core.engine import EngineError
from src.services.scanner.core.readers import ReaderUnavailable
from src.services.scanner.old_scans import MATCHER_VERSION, find_scans, make_handler


class Engine:
    def __init__(self, **answers):
        self.answers, self.asked, self.simple = answers, [], False

    def details(self):
        return {"simple": self.simple}

    def match_crop(self, picture, card_id, owned):
        self.asked.append((card_id, tuple(owned)))
        answer = self.answers.get(f"c{card_id}", "certain")
        if isinstance(answer, Exception):
            raise answer
        return CropMatch(answer, (), card_id, "variant" if answer == "certain" else None, *[None] * 7, ())


class Store:
    def __init__(self):
        self.saved, self.calls = {}, 0

    def settled(self, scan, version):
        match, old = self.saved.get((scan.name, scan.sha256), (None, 0))
        return match is not None and (match.state == "certain" or old >= version)

    def save(self, scan, match, version):
        self.calls += 1
        self.saved[scan.name, scan.sha256] = match, version

    def states(self):
        return {name: match.state for (name, _), (match, _) in self.saved.items()}


def job(position=None):
    return SimpleNamespace(total=0, done=0, counts={}, position=position)


def write(folder, name, seed=0):
    picture = np.random.default_rng(seed).integers(0, 255, (875, 600, 3)).astype(np.uint8)
    cv2.imwrite(str(folder / name), picture)


@pytest.fixture
def folder(tmp_path):
    for number, name in enumerate(("7001.jpg", "7001(1).jpg", "7001(10).jpg", "7001(2).jpg", "502.jpg")):
        write(tmp_path, name, number)
    (tmp_path / "notes.txt").write_text("mine")
    (tmp_path / "7001-copy.jpg").write_text("mine")
    return tmp_path


def fingerprint(folder):
    return {p.name: (p.read_bytes(), p.stat().st_mtime_ns, p.stat().st_mode) for p in folder.iterdir()}


def test_every_scan_once_and_no_file_is_touched(folder):
    before, store, engine, work = fingerprint(folder), Store(), Engine(c502="open"), job()
    steps = len(list(make_handler(str(folder), engine, store, lambda card: [f"own-{card}"])(work)))
    assert [name for name, _ in find_scans(str(folder))] == [
        "502.jpg", "7001.jpg", "7001(1).jpg", "7001(2).jpg", "7001(10).jpg"]
    assert (steps, work.total, work.done, work.counts) == (5, 5, 5, {"open": 1, "certain": 4})
    assert engine.asked[0] == (502, ("own-502",)) and fingerprint(folder) == before


def test_it_goes_on_after_a_stop_and_repeating_a_step_changes_nothing(folder):
    store, first = Store(), job()
    run = make_handler(str(folder), Engine(), store)(first)
    next(run), next(run)
    saved = dict(first.position)
    next(run)                                              # this step ran, but its position was never saved
    run.close()
    again = job(saved)
    again.done, again.counts = 2, {"certain": 2}
    engine = Engine()
    list(make_handler(str(folder), engine, store)(again))
    assert (again.done, again.total, len(engine.asked), store.calls) == (5, 5, 2, 5)
    assert again.counts == {"certain": 4, "skipped": 1}


def test_a_new_version_tries_only_the_open_ones_again(folder, monkeypatch):
    store = Store()
    list(make_handler(str(folder), Engine(c502="open"), store)(job()))
    monkeypatch.setattr(old_scans, "MATCHER_VERSION", MATCHER_VERSION + 1)
    engine = Engine()
    list(make_handler(str(folder), engine, store)(job()))
    assert [card for card, _ in engine.asked] == [502] and store.states()["502.jpg"] == "certain"


def test_new_content_under_an_old_name_is_a_new_scan(folder):
    store = Store()
    list(make_handler(str(folder), Engine(), store)(job()))
    write(folder, "502.jpg", 99)
    engine = Engine()
    list(make_handler(str(folder), engine, store)(job()))
    assert len(engine.asked) == 1 and len(store.saved) == 6


def test_bad_files_and_links_do_not_stop_the_job(folder):
    (folder / "1.jpg").write_bytes(b"\xff\xd8 not a picture")
    (folder / "2.jpg").write_bytes(b"")
    (folder / "3.jpg").symlink_to(folder / "502.jpg")
    os.mkfifo(folder / "4.jpg")
    store, work = Store(), job()
    list(make_handler(str(folder), Engine(), store)(work))
    assert store.states()["1.jpg"] == "open"
    assert (work.counts, work.done) == ({"open": 1, "unreadable": 3, "certain": 5}, 9)


class Outage(Engine):
    """Fails for the given calls, counted from 1, with the reader's outage; works otherwise."""
    def __init__(self, calls, code="reader_failed"):
        super().__init__()
        self.calls, self.code = calls, code

    def match_crop(self, picture, card_id, owned):
        match = super().match_crop(picture, card_id, owned)
        if len(self.asked) in self.calls:
            raise EngineError(self.code, "no answer")
        return match


def test_an_outage_is_no_result_and_the_picture_is_tried_again(folder):
    store, work = Store(), job()
    list(make_handler(str(folder), Outage({1, 3}), store)(work))
    assert set(store.states().values()) == {"certain"} and len(store.saved) == store.calls == 5
    assert (work.done, work.counts, work.position) == (5, {"certain": 5}, {"last": "7001(10).jpg"})


@pytest.mark.parametrize("calls, saved", [(range(1, 99), 0), (range(3, 99), 2)])
def test_a_longer_outage_ends_the_job_and_a_later_start_leaves_nothing_out(folder, calls, saved):
    store, work = Store(), job()
    with pytest.raises(EngineError):
        list(make_handler(str(folder), Outage(calls), store)(work))
    assert len(store.saved) == saved and "open" not in store.states().values()
    list(make_handler(str(folder), Engine(), store)(job(work.position)))
    assert len(store.saved) == 5 and set(store.states().values()) == {"certain"}


def test_an_outage_after_a_first_failure_does_not_blame_that_picture(folder):
    """The second one fails, the third is read, then nothing works any more."""
    store, work = Store(), job()
    with pytest.raises(EngineError):
        list(make_handler(str(folder), Outage({2, *range(4, 99)}), store)(work))
    assert len(store.saved) == 2 and set(store.states().values()) == {"certain"}
    list(make_handler(str(folder), Engine(), store)(job(work.position)))
    assert len(store.saved) == 5 and set(store.states().values()) == {"certain"}


@pytest.mark.parametrize("calls", [{2}, {1}, {2, 4}, range(1, 99)])
def test_while_only_the_weaker_reader_works_an_open_scan_waits(folder, calls):
    """The others it reads for certain say nothing against that picture. The job stops before it and goes on there."""
    store, work = Store(), job()
    with pytest.raises(EngineError):
        list(make_handler(str(folder), Outage(calls, "reader_simple"), store)(work))
    before = min(calls) - 1
    assert list(store.states().values()) == ["certain"] * before == ["certain"] * work.done
    engine = Engine()
    list(make_handler(str(folder), engine, store)(job(work.position)))
    assert len(engine.asked) == 5 - before and len(store.saved) == 5 and set(store.states().values()) == {"certain"}


def test_what_the_weaker_reader_can_read_is_no_proof_against_another_picture(folder):
    """The first scan meets an outage, then only the weaker reader is there."""
    store, work, engine = Store(), job(), Engine(c502=EngineError("reader_failed", "no answer"))
    engine.simple = True
    with pytest.raises(EngineError):
        list(make_handler(str(folder), engine, store)(work))
    assert "open" not in store.states().values() and work.position is None


def test_it_waits_while_the_reader_gets_ready(folder):
    store, work = Store(), job()
    steps = len(list(make_handler(str(folder), Outage(range(1, 9), "reader_preparing"), store)(work)))
    assert steps == 13 and work.done == 5 and set(store.states().values()) == {"certain"}


def test_a_picture_that_always_fails_while_others_work_is_open(folder):
    store, work = Store(), job()
    list(make_handler(str(folder), Engine(c502=EngineError("engine_stopped", "stopped")), store)(work))
    assert store.states()["502.jpg"] == "open" and work.counts == {"certain": 4, "open": 1}


def test_a_reader_that_comes_back_during_the_check_leaves_no_scan_open(folder):
    """The second scan fails in both passes, the known one is then read, and so is the scan itself."""
    store, work = Store(), job()
    list(make_handler(str(folder), Outage({2, 6}), store)(work))
    assert set(store.states().values()) == {"certain"} and work.counts == {"certain": 5}


@pytest.mark.parametrize("code", ["reader_simple", "reader_preparing"])
def test_a_reader_that_goes_away_after_the_check_is_no_proof_against_the_scan(folder, code):
    class Going(Outage):
        def match_crop(self, picture, card_id, owned):
            self.code = code if len(self.asked) == 7 else "reader_failed"
            return super().match_crop(picture, card_id, owned)
    store, work = Store(), job()
    with pytest.raises(EngineError):
        list(make_handler(str(folder), Going({2, 6, 8}), store)(work))
    assert "open" not in store.states().values() and len(store.saved) == 4


def test_an_unknown_card_or_a_picture_the_program_stumbles_over_stays_open(folder):
    for error in (ValueError("unknown"), EngineError("recognition_failed", "failed")):
        store = Store()
        list(make_handler(str(folder), Engine(c502=error), store)(job()))
        assert store.states()["502.jpg"] == "open" and store.states()["7001.jpg"] == "certain"
    with pytest.raises(ReaderUnavailable):
        list(make_handler(str(folder), Engine(c502=ReaderUnavailable("reader_missing", "none")), Store())(job()))


def test_no_folder_means_nothing_to_do(tmp_path):
    work = job()
    assert list(make_handler(str(tmp_path / "none"), Engine(), Store())(work)) == [] and work.total == 0
