"""The second look at hard cards: its files, the program that runs the model, the questions, and the switch. No real model."""
import base64
import hashlib
import io
import os
import subprocess
import sys
import tarfile
import threading
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.services import local_model, scanning
from src.services.backup_service import is_excluded
from src.services.local_model import Cancelled, Download, DownloadFailed, Model, ModelFailed, ModelFiles
from src.services.scanner.core.helper import Answer, Question, answer, look_alikes
from src.services.second_look import SecondLook
from tests.scan_helpers import FakeEngine, Meta, catalog
from tests.test_scan_session_api import API, app  # noqa: F401
from tests.web_helpers import server  # noqa: F401

# Stands in for llama-server: says "pong" and what it got, does not start without its model, and hangs when asked to.
PROGRAM = f"""#!{sys.executable}
import json, os, sys, time
from http.server import BaseHTTPRequestHandler, HTTPServer
at = lambda name: sys.argv[sys.argv.index(name) + 1]
if open(at("--model")).read() != "model!": sys.exit(1)
class H(BaseHTTPRequestHandler):
    def say(self, status, text):
        self.send_response(status); self.end_headers(); self.wfile.write(text.encode())
    def do_GET(self): self.say(200, "ok")
    def do_POST(self):
        if self.headers["Authorization"] != "Bearer " + os.environ["LLAMA_API_KEY"]: return self.say(401, "")
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        picture, text = body["messages"][0]["content"]
        if text["text"] == "hang": time.sleep(60)
        self.say(200, json.dumps({{"choices": [{{"message": {{"content": f"{{os.getpid()}} {{at('--host')}} {{picture['image_url']['url'][-4:]}} {{body['max_tokens']}}"}}}}]}}))
    def log_message(self, *_): pass
HTTPServer((at("--host"), int(at("--port"))), H).serve_forever()
"""
posix = pytest.mark.skipif(sys.platform == "win32", reason="the stand-in for the program is a script")


def wait_for(what, seconds=20.0):
    end = time.monotonic() + seconds
    while not what():
        assert time.monotonic() < end
        time.sleep(0.01)


def packed(kind="tar.gz", program=PROGRAM):
    out, files = io.BytesIO(), {"llama-server": program, "libx.so": "lib", "LICENSE": "MIT", "llama-cli": "not needed", "../../evil": "x"}
    if kind == "zip":
        with zipfile.ZipFile(out, "w") as bundle:
            for name, text in files.items():
                bundle.writestr(name + ".exe" * name.startswith("llama"), text)
        return out.getvalue()
    with tarfile.open(fileobj=out, mode="w:gz") as bundle:
        for name, text in files.items():
            info = tarfile.TarInfo(f"llama-b1/{name}")
            info.size, info.mode = len(text), 0o755
            bundle.addfile(info, io.BytesIO(text.encode()))
        for name, target in (("libx.1.so", "libx.so"), ("libout.so", "../../libx.so"), ("libroot.so", "/etc/hosts")):
            info = tarfile.TarInfo(f"llama-b1/{name}")
            info.type, info.linkname = tarfile.SYMTYPE, target
            bundle.addfile(info)
    return out.getvalue()


class Makers:
    """The servers of the makers. ``asked``: every request with the byte it started from."""

    def __init__(self, monkeypatch, kind="tar.gz", program=PROGRAM):
        self.contents, self.asked, self.stop_after = {"model": b"model!", "eyes": b"eyes", f"p.{kind}": packed(kind, program)}, [], None
        monkeypatch.setattr(local_model.requests, "get", self.get)
        self.downloads = [Download(f"https://makers.test/{name}", len(data), hashlib.sha256(data).hexdigest()) for name, data in self.contents.items()]

    def files(self, folder):
        *model, program = self.downloads
        return ModelFiles(str(folder), program, tuple(model))

    def get(self, url, headers, **_):
        name, start = url.rsplit("/", 1)[1], int(headers.get("Range", "bytes=0-")[6:-1])
        self.asked.append((name, start))

        def blocks(_size):
            for at in range(start, len(self.contents[name]), 3):
                if self.stop_after == (name, at):
                    raise local_model.requests.ConnectionError
                yield self.contents[name][at:at + 3]
        return Got(206 if start else 200, blocks)


class Got:
    def __init__(self, status_code, iter_content):
        self.status_code, self.iter_content = status_code, iter_content

    def raise_for_status(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass


# -- the files ------------------------------------------------------------


@pytest.mark.parametrize("kind", ["tar.gz", "zip"])
def test_the_download_is_unpacked_without_what_is_not_needed(tmp_path, monkeypatch, kind):
    files, seen = Makers(monkeypatch, kind).files(tmp_path / "a" / "model"), []
    assert not files.ready() and not files.there()
    files.fetch(seen.append, threading.Event())
    assert files.ready() and seen == sorted(seen) and seen[-1] == files.total
    for _start in range(2):
        files.unpack(threading.Event())
    assert sorted(os.listdir(files.server.parent)) == ["LICENSE", *(["libx.1.so"] if kind == "tar.gz" else []), "libx.so", files.server.name]
    assert sorted(os.listdir(tmp_path)) == ["a"] and sorted(os.listdir(files.folder)) == ["eyes", "model", f"p.{kind}", "program"]
    files.delete()
    assert not files.there()


def test_a_download_that_broke_off_goes_on_where_it_was(tmp_path, monkeypatch):
    makers = Makers(monkeypatch)
    files, makers.stop_after = makers.files(tmp_path), ("model", 3)
    with pytest.raises(DownloadFailed, match="online"):
        files.fetch(lambda _done: None, threading.Event())
    assert not files.ready() and files.there()
    makers.stop_after = None
    files.fetch(lambda _done: None, threading.Event())
    assert files.ready() and makers.asked[:2] == [("model", 0), ("model", 3)]


def test_a_file_that_is_not_what_its_makers_published_is_not_used(tmp_path, monkeypatch):
    makers = Makers(monkeypatch)
    files, makers.contents["model"] = makers.files(tmp_path), b"nodel!"
    with pytest.raises(DownloadFailed, match="makers published"):
        files.fetch(lambda _done: None, threading.Event())
    assert not files.ready() and not list(tmp_path.glob("model*"))


@pytest.mark.parametrize("name", ["model", "eyes", "p.tar.gz"])
def test_a_file_that_was_changed_later_is_deleted_and_nothing_is_run(tmp_path, monkeypatch, name):
    makers = Makers(monkeypatch)
    files, changed = makers.files(tmp_path), tmp_path / name
    files.fetch(lambda _done: None, threading.Event())
    content = changed.read_bytes()
    changed.write_bytes(content[:-1] + b"?")
    look = SecondLook("", lambda _answer: None, files)
    look.switch(True)
    assert files.ready() and look.state().state == "ready"          # the same size
    monkeypatch.setattr(local_model.subprocess, "Popen", lambda *_a, **_k: pytest.fail("it was run"))
    monkeypatch.setattr(look, "WAIT", 0.0)
    look.offer(question("a"))
    wait_for(lambda: look.state().state == "missing")
    assert "deleted" in look.state().message and not changed.exists() and not files.server.exists() and not look.helps
    makers.asked.clear()
    look.switch(True)
    wait_for(lambda: look.state().state == "ready")
    assert makers.asked == [(name, 0)] and changed.read_bytes() == content
    look.stop()


def test_a_finished_file_of_the_right_size_is_compared_too(tmp_path, monkeypatch):
    makers = Makers(monkeypatch)
    (tmp_path / "model").write_bytes(b"nodel!")
    makers.files(tmp_path).fetch(lambda _done: None, threading.Event())
    assert (tmp_path / "model").read_bytes() == b"model!"


def test_a_program_that_was_changed_after_unpacking_is_replaced_before_the_start(tmp_path, monkeypatch):
    files = Makers(monkeypatch).files(tmp_path)
    files.fetch(lambda _done: None, threading.Event())
    files.unpack(threading.Event())
    files.server.write_text("something else")
    (files.server.parent / "libevil.so").write_text("x")
    files.unpack(threading.Event())
    assert files.server.read_text() == PROGRAM and not (files.server.parent / "libevil.so").exists()


def test_nothing_is_downloaded_onto_a_full_disk_or_after_it_was_cancelled(tmp_path, monkeypatch):
    makers = Makers(monkeypatch)
    files, cancelled = makers.files(tmp_path), threading.Event()
    cancelled.set()
    with pytest.raises(Cancelled):
        files.fetch(lambda _done: None, cancelled)
    makers.asked.clear()
    monkeypatch.setattr(local_model.shutil, "disk_usage", lambda _folder: SimpleNamespace(free=1000))
    with pytest.raises(DownloadFailed, match="1.0 GB must be free"):
        files.fetch(lambda _done: None, threading.Event())
    assert not makers.asked


@pytest.mark.parametrize("system, machine, name", [
    ("Darwin", "arm64", "macos-arm64.tar.gz"), ("Windows", "AMD64", "win-cpu-x64.zip"), ("Linux", "x86_64", "ubuntu-x64.tar.gz"),
    ("Darwin", "x86_64", None), ("Linux", "aarch64", None), ("Windows", "ARM64", None)])
def test_the_program_for_this_computer(monkeypatch, system, machine, name):
    monkeypatch.setattr(local_model.platform, "system", lambda: system)
    monkeypatch.setattr(local_model.platform, "machine", lambda: machine)
    found = local_model.program_here()
    assert found is None if name is None else found.name.endswith(name)


def test_it_is_in_no_backup():
    assert is_excluded("models/second_look/model.gguf") and not is_excluded("models/small_print/glyphs.json")


# -- the program ----------------------------------------------------------


@pytest.fixture
def files(tmp_path, monkeypatch):
    files = Makers(monkeypatch).files(tmp_path / "model")
    files.fetch(lambda _done: None, threading.Event())
    return files


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


@posix
def test_the_program_answers_only_here_and_ends_at_once(files):
    model = Model(files)
    model.start()
    pid, host, picture, words = model.ask(b"picture", "What is it?", 7).split()
    assert (host, words) == ("127.0.0.1", "7") and base64.b64encode(b"picture").decode().endswith(picture) and alive(int(pid))
    began = time.monotonic()
    model.stop()
    wait_for(lambda: not alive(int(pid)))
    assert time.monotonic() - began < 3
    with pytest.raises(ModelFailed):
        model.ask(b"picture", "Still there?", 7)


@posix
def test_the_program_ends_when_the_app_is_gone(files):
    model = Model(files)
    model.start()
    pid = int(model.ask(b"p", "?", 1).split()[0])
    model._pipe.close()                     # as the system does it when the app is killed
    wait_for(lambda: not alive(pid))


APP = """
import sys, time
from src.services.local_model import Download, Model, ModelFiles
if __name__ == "__main__":
    files = ModelFiles(sys.argv[1], Download(*eval(sys.argv[3])[2]), tuple(Download(*one) for one in eval(sys.argv[3])[:2]))
    model = Model(files)
    model.start()
    print(model.ask(b"p", "?", 1).split()[0], flush=True)
    if sys.argv[2] == "fails":
        raise RuntimeError
    if sys.argv[2] == "killed":
        time.sleep(60)
"""


@posix
@pytest.mark.parametrize("how", ["returns", "fails", "killed"])
def test_the_program_ends_with_an_app_that_ends_without_stopping_it(files, tmp_path, how):
    (tmp_path / "an_app.py").write_text(APP)
    downloads = repr([(one.url, one.size, one.sha256) for one in (*files.model, files.program)])
    app = subprocess.Popen([sys.executable, str(tmp_path / "an_app.py"), str(files.folder), how, downloads], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           env={**os.environ, "PYTHONPATH": str(Path(local_model.__file__).parents[2])}, text=True)
    pid = int(app.stdout.readline())
    if how == "killed":
        app.kill()
    app.wait(20)
    app.stdout.close()
    wait_for(lambda: not alive(pid))


@posix
def test_an_answer_has_a_time_limit_and_a_program_that_ends_does_not_start(files, monkeypatch):
    monkeypatch.setattr(Model, "LIMIT", 0.3)
    model = Model(files)
    model.start()
    with pytest.raises(ModelFailed):
        model.ask(b"p", "hang", 1)
    model.stop()
    monkeypatch.setattr(files, "unpack", lambda _stopped: files.server.write_text(f"#!{sys.executable}\nraise SystemExit(1)"))
    broken, began = Model(files), time.monotonic()
    with pytest.raises(ModelFailed):
        broken.start()
    assert time.monotonic() - began < 20


# -- the questions --------------------------------------------------------


class Asked:
    """A model that reads ``reads``, then picks the option that begins with ``picks``."""

    def __init__(self, *reads, picks):
        self.reads, self.picks, self.questions = list(reads), picks, []

    def __call__(self, _picture, question, _most_words):
        self.questions.append(question)
        options = [one for one in question.splitlines() if one[1:3] == ") "]
        return next(one[0] + ")" for one in options if one[3:].startswith(self.picks)) if options else self.reads.pop(0)


CODES = ("TSTA-EN018", "TSTA-DE018", "TSTB-EN044", "TSTC-EN013", "TSTC-EN018")


@pytest.mark.parametrize("read, code", [
    ("TSTA-EN018", "TSTA-EN018"), ("tsta en018\nTrap", "TSTA-EN018"), ("TSTA--ENO1B", "TSTA-EN018"), ("TSTA-FN018", "TSTA-EN018"), ("T5TB-1N044", "TSTB-EN044"),
    ("TSTC-EN013", None),                                       # one glyph from another printing of the card
    ("TSTA-EN019", None), ("TSTA-EN01", None), ("TSTD-EN018", None), ("UNREADABLE", None), ("", None)])
def test_a_code_counts_if_it_is_close_to_one_printing_only(read, code):
    ask = Asked(read, picks=code or "none")
    assert answer(Question("a", 1, b"p", CODES), ask).code == code


def test_a_code_that_is_not_picked_among_similar_ones_does_not_count():
    for picks in ("none of these", "TSTA-EN013"):
        assert not answer(Question("a", 1, b"p", CODES), Asked("TSTA-EN018", picks=picks))


def test_similar_codes_are_other_codes_of_every_form():
    for code in (*CODES, "SDK-001", "LOB-E001", "MVP1-ENSV6", "SBC1-DEA01"):
        assert 3 <= len(look_alikes(code)) <= 7 and code not in look_alikes(code)


@pytest.mark.parametrize("bottom, under, picks, first", [
    ("12345678 1st Edition", "NOTHING", '"1st', True), ("12345678", "1 Auflagc", '"1st', True), ("1st Edition", "NOTHING", "no line", False),
    ("1st Edition", "Limited Edition", '"1st', False), ("Edition", "NOTHING", '"1st', False)])
def test_only_a_first_edition_is_ever_said_of_the_edition(bottom, under, picks, first):
    found = answer(Question("a", 1, edition=(b"1", b"2")), Asked(bottom, under, picks=picks))
    assert found == Answer("a", 1, None, first) and bool(found) is first


# -- beside the scanner ---------------------------------------------------


class FakeModel:
    def __init__(self, _files):
        self.asked, self.stopped, self.gate, self.fails, self.no_start = [], False, threading.Event(), False, False
        self.gate.set()

    def start(self):
        if self.no_start:
            raise ModelFailed("start")

    def ask(self, picture, _question, _most_words):
        self.asked.append(picture)
        self.gate.wait(10)
        if self.stopped or self.fails:
            raise ModelFailed("stopped")
        return "UNREADABLE" if picture == b"blurred" else "1st Edition"

    def stop(self):
        self.stopped = True
        self.gate.set()


@pytest.fixture
def look(tmp_path, monkeypatch):
    """Downloaded and switched on. ``answers`` get to the scanner, ``models`` were made."""
    monkeypatch.setattr(SecondLook, "WAIT", 0.0)
    made, answers = [], []

    def make(files):
        made.append(FakeModel(files))
        for name, value in look.next.items():
            setattr(made[-1], name, value)
        return made[-1]

    monkeypatch.setattr("src.services.scanner.core.helper.answer", lambda question, ask: Answer(question.item_id, 1, None, "1st" in ask(question.edition[0], "", 1)))
    files = Makers(monkeypatch).files(tmp_path / "model")
    look = SecondLook("", answers.append, files, make)
    look.next, look.models, look.answers = {}, made, answers
    look.switch(True)
    wait_for(lambda: look.state().state == "ready")
    yield look
    look.stop()


def question(item_id, picture=b"p"):
    return Question(item_id, 1, edition=(picture,))


@pytest.mark.parametrize("read, code, found", [
    ("Lantern Keeper Ondra\nEffect Monster", "TSTA-EN018", ("Lantern Keeper Ondra", "TSTA-EN018")),
    ("Lantern Keeper Ondra", "UNREADABLE", ("Lantern Keeper Ondra", None)), ("UNREADABLE.", "TSTA-EN018", (None, None)), ("", "TSTA-EN018", (None, None))])
def test_name_and_code_of_an_unknown_card_are_read_off_the_whole_picture(read, code, found):
    asked = []

    def ask(picture, question, most_words):
        asked.append(picture)
        return code if "set code" in question else read
    one = answer(Question("a", 0, whole=b"all"), ask)
    assert (one.name, one.code) == found and bool(one) is bool(found[0]) and asked == [b"all"] * (2 if found[0] else 1)


def test_the_model_is_loaded_with_the_first_question_and_given_back_after_a_while(look, monkeypatch):
    monkeypatch.setattr(look, "IDLE", 0.2)
    assert look.helps and not look.models
    look.offer(question("a"))
    look.offer(question("b", b"blurred"))
    wait_for(lambda: look.models and look.models[0].stopped)
    assert [one.item_id for one in look.answers] == ["a"] and len(look.models) == 1 and look._worker is None
    look.offer(question("c"))
    wait_for(lambda: len(look.answers) == 2)
    assert len(look.models) == 2


def test_the_list_is_short_and_what_is_settled_is_not_asked(look):
    gate = look.next["gate"] = threading.Event()
    look.offer(question("a", b"0"))
    wait_for(lambda: look.models and look.models[0].asked)
    for number in range(1, 10):
        look.offer(question(f"card {number}", str(number).encode()))
    look.offer(question("card 9", b"sharper"))
    look.offer(Question("card 8", 0))
    gate.set()
    wait_for(lambda: len(look.answers) + len(look.models[0].asked) >= 12)
    assert look.models[0].asked == [b"0", b"4", b"5", b"6", b"7", b"sharper"]


def test_a_card_is_asked_about_three_times_at_most(look):
    for number in range(5):
        look.offer(question("a", b"blurred"))
        wait_for(lambda: not look._waiting)
    look.offer(question("b"))
    wait_for(lambda: look.answers)
    assert look.models[0].asked == [b"blurred"] * 3 + [b"p"]


def test_switched_off_its_memory_is_free_at_once_and_a_late_answer_does_not_count(look):
    gate = look.next["gate"] = threading.Event()
    look.offer(question("a"))
    wait_for(lambda: look.models and look.models[0].asked)
    assert look.state().state == "ready"
    look.switch(False)
    assert look.models[0].stopped and look.state().state == "off" and look.state().downloaded and not look.helps
    gate.set()
    look.offer(question("b"))
    wait_for(lambda: look._worker is None)
    assert not look.answers and len(look.models) == 1


@pytest.mark.parametrize("trouble, message", [("no_start", "did not start"), ("fails", "too long")])
def test_when_it_fails_scanning_goes_on_and_it_rests(look, trouble, message):
    look.next[trouble] = True
    look.offer(question("a"))
    look.offer(question("b"))
    wait_for(lambda: look.state().state == "paused")
    assert message in look.state().message and look.models[0].stopped and not look.helps
    look.offer(question("c"))
    assert not look._waiting
    look.next.clear()
    look.switch(True)
    assert look.state().message is None
    look.offer(question("d"))
    wait_for(lambda: look.answers)


def test_only_a_person_starts_the_download_and_can_end_it(tmp_path, monkeypatch):
    makers = Makers(monkeypatch)
    files, started = makers.files(tmp_path / "model"), []
    look = SecondLook("", lambda _answer: None, files)
    look.switch(True, download=False)
    assert look.state().state == "missing" and not makers.asked

    def endless(progress, cancelled):
        started.append(1)
        files.folder.mkdir(exist_ok=True)
        progress(5)
        cancelled.wait(10)
        raise Cancelled
    files.fetch = endless
    look.switch(True)
    wait_for(lambda: look.state().done_bytes == 5)
    look.switch(True)
    assert (look.state().state, look.state().download_bytes, len(started)) == ("downloading", files.total, 1)
    with pytest.raises(OSError):
        monkeypatch.setattr(look._changed, "wait_for", lambda *_a, **_k: False)
        look.delete()
    monkeypatch.undo()
    look.switch(False)
    assert look.state().state == "off"
    look.delete()
    assert not look.state().on_disk

    def broken(_progress, _cancelled):
        raise DownloadFailed("The download broke off.")
    files.fetch = broken
    look.switch(True)
    wait_for(lambda: look.state().state == "missing")
    assert look.state().message == "The download broke off." and not look.helps


def test_where_the_program_does_not_run_the_state_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(local_model, "program_here", lambda: None)
    look = SecondLook(str(tmp_path / "model"), lambda _answer: None)
    look.switch(True)
    assert look.state().state == "unavailable" and "Not available on this computer" in look.state().message and not look.helps


def test_the_scanner_hands_questions_on_only_while_somebody_answers():
    from src.services.scan_core import ScanCore

    told, got, wants = [], [], [True, False]

    class Engine(FakeEngine):
        def __init__(self, *_places, on_status, on_item, on_question):
            super().__init__()
            self.on_question = on_question

        use_helper = staticmethod(told.append)
        take_help = staticmethod(got.append)

    core = ScanCore(SimpleNamespace(_cards_cache=catalog()), make_engine=Engine)
    core._meta_type, core.wants_help, core.on_question = (lambda: Meta), lambda: wants.pop(0), got.append
    core.take_help("nobody scans yet")
    for name in ("a", "b"):
        core._start().on_question(name)
    core.take_help("answer")
    assert told == [True, False] and got == ["a", "b", "answer"]


# -- the switch -----------------------------------------------------------


def test_the_switch_and_its_state_by_api(app, look, monkeypatch):  # noqa: F811
    look.switch(False)
    monkeypatch.setattr(scanning, "second_look", look)
    app.scanner.session.second_look_switched = look.switch
    assert app.client.get(f"{API}/scan/session").json()["settings"]["second_look"] is False
    assert app.client.get(f"{API}/scan/second-look").json()["state"] == "off"
    assert app.client.patch(f"{API}/scan/session", json={"second_look": True}).json()["settings"]["second_look"] is True
    state = app.client.get(f"{API}/scan/second-look").json()
    assert (state["state"], state["message"], state["downloaded"], state["on_disk"]) == ("ready", None, True, True)
    app.client.patch(f"{API}/scan/session", json={"hands_free": False})
    assert look.helps
    state = app.client.delete(f"{API}/scan/second-look").json()
    assert (state["state"], state["downloaded"], state["on_disk"]) == ("off", False, False)
    assert app.client.get(f"{API}/scan/session").json()["settings"]["second_look"] is False


def test_only_an_admin_key_downloads_runs_or_deletes_it(app, look, monkeypatch):  # noqa: F811
    monkeypatch.setattr(scanning, "second_look", look)
    client, write, admin = app.browser(signed_in=False), app.bearer("write"), app.bearer("admin")
    for on in (True, False):
        assert client.patch(f"{API}/scan/session", json={"second_look": on}, headers=write).status_code == 403
    assert client.delete(f"{API}/scan/second-look", headers=write).status_code == 403
    assert client.patch(f"{API}/scan/session", json={"hands_free": True}, headers=write).status_code == 200
    assert client.get(f"{API}/scan/second-look", headers=write).status_code == 200
    assert client.patch(f"{API}/scan/session", json={"second_look": False}, headers=admin).status_code == 200


# -- a source that sends nothing -------------------------------------------


@pytest.mark.parametrize("stuck", ["before the answer", "in the middle"])
def test_a_download_that_gets_no_data_is_cancelled_at_once(tmp_path, monkeypatch, stuck):
    makers, waiting, release = Makers(monkeypatch), threading.Event(), threading.Event()

    def silent(url, headers, **_):
        def blocks(_size):
            yield b"mo"
            waiting.set()
            release.wait(30)

        if stuck == "before the answer":
            waiting.set()
            release.wait(30)
        return Got(200, blocks)

    monkeypatch.setattr(local_model.requests, "get", silent)
    look = SecondLook("", lambda _answer: None, makers.files(tmp_path / "model"))
    try:
        look.switch(True)
        assert waiting.wait(10)
        look.switch(False)
        wait_for(lambda: look._download is None, seconds=3.0)
        look.delete()
        assert not look.state().on_disk
    finally:
        release.set()


def test_a_file_that_is_gone_while_the_app_runs_offers_the_download_again(look):
    look._files.folder.joinpath("model").unlink()
    look.next["no_start"] = True
    look.offer(question("a"))
    wait_for(lambda: look.state().state in ("missing", "paused"))
    assert (look.state().state, look.state().message, look.state().downloaded) == ("missing", None, False)
    look.next.clear()
    look.switch(True)  # a person asks for it again
    wait_for(lambda: look.state().state == "ready")
