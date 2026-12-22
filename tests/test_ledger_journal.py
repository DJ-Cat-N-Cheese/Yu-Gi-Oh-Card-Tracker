"""The journal file: complete writes, the checksum chain, undo chains, and the repair."""

import errno
import json
import os
from datetime import datetime, timedelta

import pytest

from src import cli
from src.core.audit import audit
from src.services.ledger import journal as journal_module
from src.services.ledger import repair
from src.services.ledger import service as service_module
from src.services.ledger.journal import JournalError, JournalFault, chain
from src.services.ledger.service import LedgerService, NotFoundError
from tests.ledger_helpers import line, tx, world  # noqa: F401


def buy(ledger, key, **more):
    return ledger.record(tx("buy", line(key, 1, "1.00"), **more))


def rows(path):
    with open(path, "rb") as handle:
        return handle.read().splitlines()


def write(path, lines):
    with open(path, "wb") as handle:
        handle.write(b"".join(row + b"\n" for row in lines))


def reseal(lines):
    """Give edited lines a fitting chain again, as another version of the app would have written them."""
    out, previous = [], ""
    for row in lines:
        data = json.loads(row)
        data.pop("sum")
        body = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
        previous = chain(previous, body)
        out.append(body[:-1] + b',"sum":"' + previous.encode() + b'"}')
    return out


# ------------------------------------------------------------------------------ writing


@pytest.mark.parametrize("kept", [0, 1, 300, 5000])
def test_a_write_that_stops_halfway_leaves_the_file_as_it_was(world, monkeypatch, kept):
    """The disk is full after ``kept`` bytes, and has room again right afterwards."""
    buy(world.ledger, "a")
    saved, real, state = open(world.path, "rb").read(), os.write, {"left": kept}

    def short(fd, data):
        if state["left"] is None:
            return real(fd, data)
        if not state["left"]:
            state["left"] = None  # room again
            raise OSError(errno.ENOSPC, "No space left on device")
        done = real(fd, bytes(data[:state["left"]]))
        state["left"] -= done
        return done

    with monkeypatch.context() as patch:
        patch.setattr(journal_module.os, "write", short)
        with pytest.raises(JournalError, match="could not be saved"):
            buy(world.ledger, "b", note="n" * 4900)
    assert open(world.path, "rb").read() == saved
    assert len(world.ledger.list()) == 1
    buy(world.ledger, "c")
    assert [lot.item.key for lot in LedgerService(world.path).lots()] == ["a", "c"]


@pytest.mark.parametrize("name", ["open", "makedirs"])
def test_every_file_error_is_a_ledger_error(world, monkeypatch, name):
    buy(world.ledger, "a")
    real = getattr(os, name)

    def refuse(path, *args, **kwargs):
        if str(path).endswith("journal.jsonl") or name == "makedirs":
            raise PermissionError(errno.EACCES, "not allowed")
        return real(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(journal_module.os, name, refuse)
        with pytest.raises(JournalError):
            buy(world.ledger, "b")
    assert len(world.ledger.list()) == 1


def test_an_unfinished_line_that_cannot_be_set_aside_blocks_the_write(world):
    buy(world.ledger, "a")
    with open(world.path, "ab") as handle:
        handle.write(b'{"v":1,')
    os.mkdir(world.path + ".unfinished")
    saved = open(world.path, "rb").read()
    with pytest.raises(JournalError):
        buy(LedgerService(world.path), "b")
    assert open(world.path, "rb").read() == saved


# ------------------------------------------------------------------------------ the chain


def _remove(lines):
    return lines[:1] + lines[2:]


def _swap(lines):
    return [lines[0], lines[2], lines[1], lines[3]]


def _digit(lines):
    return [lines[0], lines[1].replace(b'"amount":100', b'"amount":900', 1), *lines[2:]]


def _twice(lines):
    return [lines[0], lines[1], lines[1], *lines[2:]]


@pytest.mark.parametrize("change, at", [(_remove, 2), (_swap, 2), (_digit, 2), (_twice, 3)])
def test_removed_moved_changed_and_doubled_lines_are_noticed(world, change, at):
    for key in "abcd":
        buy(world.ledger, key)
    write(world.path, change(rows(world.path)))
    service = LedgerService(world.path)
    with pytest.raises(JournalFault, match=f"line {at} of the ledger is damaged") as caught:
        service.book()
    assert "backup" not in str(caught.value)
    with pytest.raises(JournalFault):
        buy(service, "e")
    token = service_module.allow_incomplete.set(True)
    try:  # what comes before can be read by whoever asks for it knowingly
        assert len(service.lots()) == at - 1
        with pytest.raises(JournalFault):
            buy(service, "e")
    finally:
        service_module.allow_incomplete.reset(token)


@pytest.mark.parametrize("edit", [
    lambda d: d.update(v=2), lambda d: d.update(colour="red"),
    lambda d: d["changes"][0]["value"].update(newfield=1)])
def test_a_newer_version_is_named_as_such(world, edit):
    buy(world.ledger, "a")
    data = json.loads(rows(world.path)[0])
    edit(data)
    write(world.path, reseal([json.dumps(data).encode()]))
    service = LedgerService(world.path)
    with pytest.raises(JournalFault, match="newer version") as caught:
        service.book()
    assert caught.value.fault.kind == "newer" and "update the app" in str(caught.value)
    assert service.fault().kind == "newer"
    with pytest.raises(JournalFault):
        buy(service, "b")


def test_a_newer_version_with_another_checksum_rule_is_not_called_damaged(world):
    buy(world.ledger, "a")
    buy(world.ledger, "b")
    write(world.path, [row.replace(b'"v":1', b'"v":2').replace(b'"sum":"', b'"sum":"00')[:-4] + b'"}' for row in rows(world.path)])
    with pytest.raises(JournalFault, match="newer version"):
        LedgerService(world.path).book()
    assert repair.propose(world.path).state == "newer"


# ------------------------------------------------------------------------------ undo of undo


@pytest.mark.parametrize("length", [1, 2, 3, 4, 5])
def test_an_undo_chain_and_its_flags_always_agree_with_the_records(world, length):
    first = world.ledger.record(tx("buy", line("a", 1, "1.00")), request_id="K")
    last = first.operation_id
    for _ in range(length):
        last = world.ledger.undo(last).operation_id
    there = length % 2 == 0
    for ledger in (world.ledger, LedgerService(world.path)):
        flags = {op["id"]: op["undone"] for op in ledger.operations()}
        assert flags[first.operation_id] is not there
        assert len(ledger.list()) == (1 if there else 0)
    again = world.ledger.record(tx("buy", line("a", 1, "1.00")), request_id="K")
    assert again.replayed is there and len(world.ledger.list()) == 1
    world.ledger.undo()
    assert world.ledger.list() == []
    with pytest.raises(NotFoundError):
        world.ledger.undo()


# ------------------------------------------------------------------------------ repair


@pytest.mark.parametrize("change", [_remove, _swap, _digit, _twice, lambda l: [l[0], l[1][:40], *l[2:]]])
def test_the_history_brings_back_exactly_what_was_written(world, change):
    for key in "abcd":
        buy(world.ledger, key)
    good = open(world.path, "rb").read()
    write(world.path, change(rows(world.path)))
    broken = open(world.path, "rb").read()

    found = repair.propose(world.path)
    assert found.state == "damaged" and found.can_save and found.balance["acquired"] == 400
    assert open(world.path, "rb").read() == broken, "a proposal changes nothing"
    if change is not _twice and change is not _swap:
        assert [(c.seq, c.status) for c in found.changed] == [(2, "restored")] and not found.lost
    kept = repair.save(world.ledger.journal, found.token, accept_lost=bool(found.lost))
    assert open(world.path, "rb").read() == good
    assert open(kept, "rb").read() == broken
    assert len(world.ledger.list()) == 4
    buy(world.ledger, "e")
    assert audit.query(entity_type="ledger")["items"][1]["action"] == "repair"


def test_big_operations_come_back_too(world):
    world.ledger.record(tx("buy", *[line(f"k{n}", 1, "0.10") for n in range(300)]))
    world.ledger.run("many", lambda d: [d.put("note", str(n), {"n": n}) for n in range(60)] and {})
    buy(world.ledger, "z")
    good = open(world.path, "rb").read()
    write(world.path, [b"\0\0", b"garbage", rows(world.path)[2]])
    found = repair.propose(world.path)
    assert [c.status for c in found.changed] == ["restored", "restored"]
    repair.save(world.ledger.journal, found.token)
    assert open(world.path, "rb").read() == good


def test_what_the_history_does_not_have_is_lost_only_with_the_owners_yes(world, tmp_path):
    for key in "abcd":
        buy(world.ledger, key)
    audit.set_directory(str(tmp_path / "other history"))
    lines = rows(world.path)
    write(world.path, [lines[0], b"{broken", *lines[2:]])
    found = repair.propose(world.path)
    assert [(c.seq, c.status) for c in found.changed] == [(2, "lost"), (3, "unproven")]
    with pytest.raises(repair.RepairRefused, match="accepted"):
        repair.save(world.ledger.journal, found.token)
    repair.save(world.ledger.journal, found.token, accept_lost=True)
    assert [lot.item.key for lot in world.ledger.lots()] == ["a", "c", "d"]
    assert [op["name"] for op in world.ledger.operations()][2] == repair.LOST
    buy(world.ledger, "e")
    assert repair.propose(world.path).state == "ok"


def test_a_changed_amount_the_history_does_not_know_is_shown_not_hidden(world, tmp_path):
    for key in "abc":
        buy(world.ledger, key)
    audit.set_directory(str(tmp_path / "other history"))
    write(world.path, _digit(rows(world.path)))
    found = repair.propose(world.path)
    assert [(c.seq, c.status) for c in found.changed][0] == (2, "unproven") and "amounts" in found.changed[0].note
    assert found.balance["acquired"] == 1100 and found.lost


def test_cutting_keeps_only_what_comes_before(world):
    for key in "abcd":
        buy(world.ledger, key)
    write(world.path, _digit(rows(world.path)))
    found = repair.propose(world.path, "cut")
    assert [c.status for c in found.changed] == ["removed"] * 3 and found.kept == 1
    repair.save(world.ledger.journal, found.token, "cut", accept_lost=True)
    assert [lot.item.key for lot in world.ledger.lots()] == ["a"]


def test_a_repair_that_does_not_add_up_or_is_outdated_is_not_saved(world, tmp_path):
    bought = buy(world.ledger, "a").result["id"]
    world.ledger.record(tx("sell", line("a", 1, "2.00", sources=[{"lot": f"{bought}:1", "quantity": 1}])))
    audit.set_directory(str(tmp_path / "other history"))
    write(world.path, [b"{broken", rows(world.path)[1]])
    found = repair.propose(world.path)
    assert found.problems and not found.can_save
    with pytest.raises(repair.RepairRefused, match="add up"):
        repair.save(world.ledger.journal, found.token, accept_lost=True)
    with pytest.raises(repair.RepairRefused, match="changed since"):
        repair.save(world.ledger.journal, "another", accept_lost=True)


def test_entries_missing_at_the_end_are_named_and_added_only_on_request(world):
    for key in "abc":
        buy(world.ledger, key)
    good = open(world.path, "rb").read()
    write(world.path, rows(world.path)[:1])
    found = repair.propose(world.path)
    assert (found.state, len(found.changed), [(c.seq, c.status) for c in found.later]) == (
        "ok", 0, [(2, "missing"), (3, "missing")])
    found = repair.propose(world.path, include_later=True)
    repair.save(world.ledger.journal, found.token, include_later=True)
    assert open(world.path, "rb").read() == good


def test_the_command_line_shows_first_and_saves_with_yes(world, tmp_path, capsys):
    for key in "abc":
        buy(world.ledger, key)
    here = ["--data-dir", str(tmp_path)]
    assert cli.main(["ledger", "check", *here]) == 0
    write(world.path, _remove(rows(world.path)))
    assert cli.main(["ledger", "check", *here]) == 1
    capsys.readouterr()
    assert cli.main(["ledger", "repair", *here]) == 0
    assert json.loads(capsys.readouterr().out)["changed"][0]["status"] == "restored"
    assert len(rows(world.path)) == 2
    assert cli.main(["ledger", "repair", "--yes", *here]) == 0
    assert len(rows(world.path)) == 3 and cli.main(["ledger", "check", *here]) == 0


# ------------------------------------------------------------------------------ several timelines


def keys_of(data):
    return [change["value"]["lines"][0]["item"]["key"] for row in data.splitlines() for change in json.loads(row)["changes"]]


def forget(folder, *numbers, amount=None):
    """Take these entries out of the history, or give them another amount there."""
    for month in folder.glob("*.jsonl"):
        out = []
        for row in month.read_text().splitlines():
            entry = json.loads(row)
            if (entry["metadata"].get("ledger") or {}).get("seq") in numbers:
                if amount is None:
                    continue
                [value] = entry["after"].values()
                value["lines"][0]["amount"] = amount
            out.append(json.dumps(entry) + "\n")
        month.write_text("".join(out))


@pytest.fixture
def forked(world):
    """The file has a, b, c, d. The history also knows a, b, x, y: a backup was tried out, then the newer file put back."""
    buy(world.ledger, "a"), buy(world.ledger, "b")
    short = rows(world.path)
    buy(world.ledger, "c"), buy(world.ledger, "d")
    whole = rows(world.path)
    write(world.path, short)
    buy(world.ledger, "x"), buy(world.ledger, "y")
    world.y = rows(world.path)[-1]
    write(world.path, whole)
    world.good = open(world.path, "rb").read()
    return world


def _more(row):
    return row.replace(b'"amount":100', b'"amount":900', 1)


@pytest.mark.parametrize("change", [
    lambda l: [*l[:2], l[2][:-20], l[3]], lambda l: [*l[:2], b"\0" * 40, l[3]], lambda l: [*l[:2], l[3]],
    lambda l: [*l[:3], _more(l[3])], lambda l: [*l[:2], *map(_more, l[2:])]])
def test_the_file_decides_which_continuation_is_right(forked, change):
    write(forked.path, change(rows(forked.path)))
    found = repair.propose(forked.path)
    assert found.data == forked.good and not found.lost and {c.status for c in found.changed} == {"restored"}
    assert [c.status for c in found.later] == ["missing", "missing"], "x and y were saved once; nobody said they may go"


def test_if_the_file_does_not_decide_the_owner_does(forked):
    write(forked.path, [*rows(forked.path)[:2], b"\0" * 40])
    found = repair.propose(forked.path)
    [row] = found.changed
    assert (row.status, found.lost, len(row.candidates)) == ("lost", 1, 2) and "nothing in the file" in row.note
    for candidate in row.candidates:
        pick = {3: candidate.operation_id}
        chosen = repair.propose(forked.path, choose=pick)
        assert [(c.status, c.operation_id) for c in chosen.changed] == [("unproven", candidate.operation_id)]
        with pytest.raises(repair.RepairRefused, match="accepted"):
            repair.save(forked.ledger.journal, chosen.token, choose=pick)


@pytest.mark.parametrize("put", [[], [b"\0" * 40]])
def test_an_intact_entry_never_makes_room_for_another_timeline(world, monkeypatch, put):
    """The right continuation is not in the history at all; the history only knows the other one."""
    buy(world.ledger, "a"), buy(world.ledger, "b")
    short = rows(world.path)
    buy(world.ledger, "x"), buy(world.ledger, "y")
    write(world.path, short)
    with monkeypatch.context() as patch:
        patch.setattr(audit, "record", lambda *args, **kwargs: None)
        buy(world.ledger, "c"), buy(world.ledger, "d"), buy(world.ledger, "e")
    lines = rows(world.path)
    write(world.path, [*lines[:2], *put, *lines[3:]])
    found = repair.propose(world.path)
    assert keys_of(found.data) == ["a", "b", "d", "e"]
    assert found.changed[0].status == "lost" and len(found.changed[0].candidates) == 1
    assert {c.status for c in found.changed} == {"lost", "unproven"}
    picked = repair.propose(world.path, choose={3: found.changed[0].candidates[0].operation_id})
    assert keys_of(picked.data) == ["a", "b", "x", "d", "e"] and picked.lost


def test_every_readable_line_is_kept_or_named(forked):
    whole = rows(forked.path)
    write(forked.path, whole[:2])
    buy(LedgerService(forked.path), "z")
    write(forked.path, [*rows(forked.path), *whole[2:]])  # z fits; c and d belong to another timeline
    found = repair.propose(forked.path)
    named = {c.operation_id for c in found.changed if c.status == "removed"}
    there = {json.loads(row)["op"] for row in found.data.splitlines()}
    assert {json.loads(row)["op"] for row in rows(forked.path)} == named | there and found.lost
    # c and d fit here, a stray y does not: it only goes with its own row and the owner's yes.
    write(forked.path, [*whole[:2], forked.y[:-34] + b"0" * 32 + b'"}', *whole[2:]])
    found = repair.propose(forked.path)
    assert found.data == forked.good and [(c.status, c.operation_id) for c in found.changed] == [("removed", json.loads(forked.y)["op"])]
    assert found.lost == 1


def test_a_history_entry_with_another_amount_does_not_count_as_restored(world, tmp_path):
    for key in "abc":
        buy(world.ledger, key)
    forget(tmp_path / "audit", 2, amount=7700)
    lines = rows(world.path)
    write(world.path, [lines[0], b"{broken", lines[2]])
    found = repair.propose(world.path)
    assert found.changed[0].status == "lost" and "restored" not in {c.status for c in found.changed}
    assert b"7700" not in found.data
    # Nor is it offered where nothing else in the file would contradict it.
    for cut_off in ([lines[0]], [lines[0], b"{broken"]):
        write(world.path, cut_off)
        found = repair.propose(world.path, include_later=True)
        assert b"7700" not in found.data and not found.later and not [c for row in found.changed for c in row.candidates]


def test_a_gap_in_the_numbers_is_damage_even_with_fitting_checksums(world):
    for key in "abc":
        buy(world.ledger, key)
    first, _, third = rows(world.path)
    write(world.path, reseal([first, third]))
    with pytest.raises(JournalFault, match="entry 3 where 2 is expected"):
        LedgerService(world.path).book()


# ------------------------------------------------------------------------------ one changed byte


@pytest.mark.parametrize("at", [0, 1, 2])
@pytest.mark.parametrize("old, new", [
    (b'"actor"', b'"bctor"'), (b'"v":1', b'"v":3'), (b'"undoes"', b'"undods"'), (b'"seq":', b'"seq":7'), (b'"op":"o', b'"op":"x')])
def test_one_changed_byte_is_damage_and_there_is_a_way_out(world, tmp_path, at, old, new):
    for key in "abc":
        buy(world.ledger, key)
    good, lines = open(world.path, "rb").read(), rows(world.path)
    lines[at] = lines[at].replace(old, new, 1)
    write(world.path, lines)
    assert LedgerService(world.path).fault().kind == "damaged"
    found = repair.propose(world.path)
    assert found.can_save and found.data == good
    audit.set_directory(str(tmp_path / "other history"))  # without the history: everything is named, nothing is stuck
    found = repair.propose(world.path)
    assert found.can_save and len(found.data.splitlines()) == 3
    assert found.lost or found.data == good, "a damaged number is proven by the checksum alone"
    cut = repair.propose(world.path, "cut")
    assert cut.can_save and cut.lost == 3 - at
    repair.save(world.ledger.journal, cut.token, "cut", accept_lost=True)
    assert len(LedgerService(world.path).list()) == at


def test_two_damages_that_look_newer_are_still_damage_while_later_lines_are_ours(world):
    for key in "abc":
        buy(world.ledger, key)
    good, lines = open(world.path, "rb").read(), rows(world.path)
    write(world.path, [lines[0], _more(lines[1]).replace(b'"v":1', b'"v":3'), lines[2]])
    assert LedgerService(world.path).fault().kind == "damaged" and repair.propose(world.path).data == good


def test_a_really_newer_file_stays_untouched(world):
    for key in "abcd":
        buy(world.ledger, key)
    lines = rows(world.path)
    data = [json.loads(row) for row in lines]
    data[2]["v"] = data[3]["v"] = 2
    newer = reseal([json.dumps(row).encode() for row in data])
    other_rule = [*lines[:2], *(row.replace(b'"v":1', b'"v":2').replace(b'"sum":"', b'"sum":"00')[:-4] + b'"}' for row in lines[2:])]
    for content in (newer, other_rule, [newer[0], b"{broken", *newer[2:]]):
        write(world.path, content)
        for mode in ("restore", "cut"):
            found = repair.propose(world.path, mode)
            assert found.state == "newer" and not found.can_save
            with pytest.raises(repair.RepairRefused, match="newer"):
                repair.save(world.ledger.journal, found.token, mode, accept_lost=True)
        assert rows(world.path) == content


# ------------------------------------------------------------------------------ after a repair with a loss


def test_the_history_learns_the_new_checksums(world, tmp_path):
    """Six entries, the second is lost for good. After the repair any other damage can be undone completely."""
    for key in "abcdef":
        buy(world.ledger, key)
    forget(tmp_path / "audit", 2)
    lines = rows(world.path)
    write(world.path, [lines[0], b"{broken", *lines[2:]])
    found = repair.propose(world.path)
    assert found.changed[0].status == "lost" and keys_of(found.data) == list("acdef")
    repair.save(world.ledger.journal, found.token, accept_lost=True)
    good, lines = open(world.path, "rb").read(), rows(world.path)
    for at in range(5):
        write(world.path, [*lines[:at], lines[at][:40], *lines[at + 1:]])
        found = repair.propose(world.path)
        assert [(c.seq, c.status) for c in found.changed] == [(at + 1, "restored")]
        assert found.data == good and not found.later and not found.lost
    write(world.path, lines)
    assert LedgerService(world.path).missing() == []


def test_the_same_proposal_can_be_saved_later(world, tmp_path, monkeypatch):
    for key in "abc":
        buy(world.ledger, key)
    audit.set_directory(str(tmp_path / "other history"))
    lines = rows(world.path)
    write(world.path, [lines[0], b"{broken", lines[2]])
    token = repair.propose(world.path).token

    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return super().now(tz) + timedelta(minutes=5)

    monkeypatch.setattr(repair, "datetime", Later)
    repair.save(world.ledger.journal, token, accept_lost=True)


# ------------------------------------------------------------------------------ saved entries that are missing


def test_a_cut_off_entry_is_noticed_and_stays_visible_until_it_is_dealt_with(world):
    for key in "abc":
        buy(world.ledger, key)
    good = open(world.path, "rb").read()
    with open(world.path, "wb") as handle:
        handle.write(good[:-30])  # in the middle of the last line: looks like a write that never finished
    service = LedgerService(world.path)
    assert service.fault() is None and [(m.seq, m.status) for m in service.missing()] == [(3, "missing")]
    buy(service, "d")  # writing goes on, and the entry stays visible, also after a restart
    for ledger in (service, LedgerService(world.path)):
        assert [m.seq for m in ledger.missing()] == [3]
    found = repair.propose(world.path, include_later=True)  # brought back now it comes last
    assert [(c.seq, c.status) for c in found.changed] == [(4, "restored")] and found.can_save and not found.lost
    repair.save(service.journal, found.token, include_later=True)
    assert keys_of(open(world.path, "rb").read()) == ["a", "b", "d", "c"]
    assert service.missing() == [] and LedgerService(world.path).missing() == []


def test_the_first_write_compares_with_the_history(world, caplog):
    for key in "ab":
        buy(world.ledger, key)
    write(world.path, rows(world.path)[:1])
    buy(LedgerService(world.path), "c")
    assert "saved entries are missing" in caplog.text


def test_the_owner_can_go_on_without_missing_entries(world):
    for key in "abc":
        buy(world.ledger, key)
    write(world.path, rows(world.path)[:1])
    service = LedgerService(world.path)
    token = repair.missing_token(service.missing())
    with pytest.raises(repair.RepairRefused, match="changed"):
        service.accept_missing("another")
    service.accept_missing(token)
    assert service.missing() == [] and LedgerService(world.path).missing() == []
    buy(service, "d")
    write(world.path, rows(world.path)[:1])  # only what was agreed to is forgotten
    assert len(LedgerService(world.path).missing()) == 1


def test_a_missing_entry_does_not_overwrite_what_was_changed_since(world):
    order = buy(world.ledger, "a").result["id"]
    short = rows(world.path)
    world.ledger.update(order, tx("buy", line("a", 1, "5.00", id="1")))
    write(world.path, short)
    LedgerService(world.path).update(order, tx("buy", line("a", 1, "7.00", id="1")))
    found = repair.propose(world.path, include_later=True)
    assert found.state == "ok" and not found.changed and "changed again since" in found.later[0].note


def test_after_a_cut_nothing_is_reported_as_missing(world):
    for key in "abcd":
        buy(world.ledger, key)
    lines = rows(world.path)
    write(world.path, [lines[0], b"{broken", *lines[2:]])
    found = repair.propose(world.path, "cut")
    assert [c.status for c in found.changed] == ["removed"] * 3 and [c.seq for c in found.later] == [2]
    repair.save(world.ledger.journal, found.token, "cut", accept_lost=True)
    assert LedgerService(world.path).missing() == []


def test_a_deleted_ledger_is_noticed(world):
    buy(world.ledger, "a")
    os.remove(world.path)
    assert len(LedgerService(world.path).missing()) == 1


def test_the_command_line_accepts_missing_entries(world, tmp_path, capsys):
    for key in "ab":
        buy(world.ledger, key)
    write(world.path, rows(world.path)[:1])
    here = ["--data-dir", str(tmp_path)]
    assert cli.main(["ledger", "check", *here]) == 1
    assert cli.main(["ledger", "repair", "--accept-missing", *here]) == 0
    assert cli.main(["ledger", "check", *here]) == 1
    assert cli.main(["ledger", "repair", "--accept-missing", "--yes", *here]) == 0
    assert cli.main(["ledger", "check", *here]) == 0
    capsys.readouterr()
