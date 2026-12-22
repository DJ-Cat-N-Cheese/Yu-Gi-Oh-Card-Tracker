"""Several processes writing one ledger: nothing is lost, sold twice or written half."""

import json
import multiprocessing
import os
import time

import pytest

from src.core.audit import audit
from src.services.ledger import process_lock as locking
from src.services.ledger.book import LedgerError
from src.services.ledger.journal import JournalError
from src.services.ledger.service import LedgerService
from tests.ledger_helpers import line, tx, world  # noqa: F401

PROCESSES, ROUNDS = 4, 25


def _write(path, number, begin, results):
    """One process: its own purchases, a purchase all of them send, and a race for scarce copies."""
    audit.set_directory(os.path.join(os.path.dirname(path), "audit"))
    ledger = LedgerService(path)
    begin.wait(60)
    sold = 0
    for index in range(ROUNDS):
        ledger.record(tx("buy", line(f"own{number}", 1, "1.00")), request_id=f"{number}-{index}")
        ledger.record(tx("buy", line("shared", 1, "2.00")), request_id=f"shared-{index}")
        try:
            ledger.record(tx("adjust", line("scarce", 1, reason="given_away"), date="2026-12-02"))
            sold += 1
        except LedgerError:
            pass
    results.put(sold)


def _hold(path, seconds, ready, die):
    with locking.process_lock(path):
        ready.set()
        if die:
            os._exit(1)
        time.sleep(seconds)


def _finish(workers):
    for worker in workers:
        worker.join(120)
        assert worker.exitcode is not None, "a process hangs"


def test_processes_writing_at_once_lose_nothing_and_sell_nothing_twice(world):
    scarce = PROCESSES * ROUNDS // 2
    world.ledger.record(tx("buy", line("scarce", scarce, "100.00")))
    spawn = multiprocessing.get_context("spawn")
    begin, results = spawn.Event(), spawn.Queue()
    workers = [spawn.Process(target=_write, args=(world.path, n, begin, results)) for n in range(PROCESSES)]
    for worker in workers:
        worker.start()
    begin.set()
    sold = [results.get(timeout=120) for _ in workers]
    _finish(workers)
    assert [w.exitcode for w in workers] == [0] * PROCESSES
    assert sum(sold) == scarce

    for ledger in (world.ledger, LedgerService(world.path)):  # the one that was open all along, and a fresh one
        remaining = {}
        for lot in ledger.lots():
            remaining[lot.item.key] = remaining.get(lot.item.key, 0) + lot.remaining
        assert remaining == {"scarce": 0, "shared": ROUNDS, **{f"own{n}": ROUNDS for n in range(PROCESSES)}}
        assert ledger.book().balance()["difference"] == 0
    with open(world.path, encoding="utf-8") as handle:
        numbers = [json.loads(row)["seq"] for row in handle]
    assert numbers == list(range(1, 1 + 1 + PROCESSES * ROUNDS + ROUNDS + scarce))


def test_what_another_process_saved_is_seen_and_reported(world):
    world.ledger.record(tx("buy", line("a", 1, "1.00")))
    heard = []
    world.ledger.add_listener(lambda op: heard.append(op.summary))
    other = LedgerService(world.path)
    other.record(tx("buy", line("b", 2, "3.00")))
    assert heard == []
    assert [lot.item.key for lot in world.ledger.lots()] == ["a", "b"]
    assert len(heard) == 1 and "2x Thing b" in heard[0]
    world.ledger.undo()  # and it can be undone from here
    assert [lot.item.key for lot in other.lots()] == ["a"]


def test_only_new_lines_are_read_unless_the_file_is_another_one(world, tmp_path):
    world.ledger.record(tx("buy", line("a", 1, "1.00")))
    before = world.ledger.journal.operations[0]
    other = LedgerService(world.path)
    other.record(tx("buy", line("b", 1, "1.00")))
    world.ledger.book()
    assert world.ledger.journal.operations[0] is before
    # Same file, longer, but with another past (a restored backup): read completely.
    past = LedgerService(str(tmp_path / "past" / "journal.jsonl"))
    for key in ("x", "y", "z"):
        past.record(tx("buy", line(key, 1, "1.00")))
    with open(past.path, "rb") as source, open(world.path, "r+b") as target:
        target.write(source.read())
        target.truncate()
    assert [lot.item.key for lot in world.ledger.lots()] == ["x", "y", "z"]


def test_a_busy_ledger_refuses_after_a_while_and_writes_nothing(world, monkeypatch):
    world.ledger.record(tx("buy", line("a", 1, "1.00")))
    spawn = multiprocessing.get_context("spawn")
    ready = spawn.Event()
    holder = spawn.Process(target=_hold, args=(world.path + ".lock", 3.0, ready, False))
    holder.start()
    assert ready.wait(60)
    monkeypatch.setattr(locking.process_lock.__wrapped__, "__defaults__", (0.2,))
    with pytest.raises(JournalError, match="another process"):
        world.ledger.record(tx("buy", line("b", 1, "1.00")))
    assert len(world.ledger.lots()) == 1  # reading goes on
    _finish([holder])
    world.ledger.record(tx("buy", line("b", 1, "1.00")))


def test_a_process_that_dies_leaves_no_lock(world):
    spawn = multiprocessing.get_context("spawn")
    ready = spawn.Event()
    holder = spawn.Process(target=_hold, args=(world.path + ".lock", 0, ready, True))
    os.makedirs(os.path.dirname(world.path), exist_ok=True)
    holder.start()
    _finish([holder])
    world.ledger.record(tx("buy", line("a", 1, "1.00")))


def test_without_file_locks_nothing_is_written(world, monkeypatch):
    def unsupported(*_):
        raise OSError("locks are not supported here")

    monkeypatch.setattr(locking, "_try_lock", unsupported)
    with pytest.raises(JournalError, match="not supported"):
        world.ledger.record(tx("buy", line("a", 1, "1.00")))
    assert not os.path.exists(world.path)
