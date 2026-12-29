import os
import random
import shutil
import socket
import sys
import tempfile

import pytest


def pytest_configure(config):
    """Isolate test CWD into a temp directory so tests never mutate repo data/ or config.json."""
    repo_root = str(config.rootpath)
    if repo_root not in sys.path:
        sys.path.insert(0, repo_root)

    config._openyugi_original_cwd = os.getcwd()
    config._openyugi_isolated_cwd = tempfile.mkdtemp(prefix="openyugi-pytest-")
    os.chdir(config._openyugi_isolated_cwd)
    os.environ["OPENYUGI_AUTO_UPDATES"] = "off"  # a test that starts the app must not fetch anything
    # Tests replace services in this process; a job in a child process would not see that (tests/test_job_child.py
    # switches it on where it is the subject).
    os.environ.setdefault("OPENYUGI_JOBS_IN_PROCESS", "1")
    if os.environ.get("OPENYUGI_READ_WITH_DOCTR") != "1":       # that test alone downloads docTR's models
        _stay_at_home()


def _stay_at_home():
    """No test reaches the internet. One that forgot its stand-in downloaded the whole card database, and later tests found it."""
    look_up = socket.getaddrinfo

    def only_here(host, *args, **kwargs):
        name = host.decode() if isinstance(host, bytes) else host
        if name and name != "localhost" and not name.replace(".", "").isdigit() and ":" not in name:
            raise socket.gaierror(f"A test asked for {name}. Tests have no internet: give it a stand-in.")
        return look_up(host, *args, **kwargs)

    socket.getaddrinfo = only_here


def pytest_collection_modifyitems(items):
    """``OPENYUGI_TEST_ORDER=7``: the files, and the tests in each, in a random order that is the same for the same number."""
    seed = os.environ.get("OPENYUGI_TEST_ORDER")
    if seed:
        order = random.Random(seed)
        files = {}
        for item in items:
            files.setdefault(item.path, []).append(item)
        groups = list(files.values())
        order.shuffle(groups)
        for group in groups:
            order.shuffle(group)
        items[:] = [item for group in groups for item in group]


def pytest_unconfigure(config):
    """Restore original working directory and remove the temporary test workspace."""
    original_cwd = getattr(config, "_openyugi_original_cwd", None)
    if original_cwd and os.path.isdir(original_cwd):
        os.chdir(original_cwd)

    isolated_cwd = getattr(config, "_openyugi_isolated_cwd", None)
    if isolated_cwd and os.path.isdir(isolated_cwd):
        shutil.rmtree(isolated_cwd, ignore_errors=True)


@pytest.fixture(autouse=True, scope="module")
def nothing_left_by_a_file(request):
    """Also what the fixtures of a whole test file made."""
    from tests.nothing_left import Memory, nothing_left

    with nothing_left(request.config._openyugi_isolated_cwd, Memory()):
        yield


@pytest.fixture(autouse=True, scope="module")
def _memory(nothing_left_by_a_file):
    """Filled by the first test, after the fixtures of the file."""
    return []


@pytest.fixture(autouse=True)
def nothing_left_by_a_test(request, _memory):
    """Every test starts with an empty data folder and services that remember nothing. The folder is the same one for all,
    because some modules take its address when they are loaded. Has to come before ``monkeypatch``, to be undone after it."""
    from tests.nothing_left import Memory, nothing_left

    if not _memory:
        _memory.append(Memory())
    with nothing_left(request.config._openyugi_isolated_cwd, _memory[0]):
        yield


@pytest.fixture(autouse=True)
def own_accounts(tmp_path, monkeypatch):
    """Multi-user: every test has its own account list, which begins with the configured single account; no
    test writes data/users.json in the working directory."""
    from src.services import users

    monkeypatch.setattr(users.user_store, "path", str(tmp_path / "users.json"))
    monkeypatch.setattr(users.user_store, "_users", {})
    monkeypatch.setattr(users.user_store, "_signature", None)
    from src.services import invitations

    monkeypatch.setattr(invitations.invitations, "path", str(tmp_path / "invitations.json"))
    monkeypatch.setattr(invitations.invitations, "policy_path", str(tmp_path / "registration.json"))
    return users.user_store


@pytest.fixture(autouse=True)
def no_waiting_between_requests(nothing_left_by_a_test, monkeypatch, request):
    """Requests to a source are spaced; tests replace the request and need not wait."""
    if "real_spacing" not in request.fixturenames:
        monkeypatch.setattr("src.services.sources.SPACING.wait", lambda _: 0.0)


@pytest.fixture(autouse=True)
def locks_in_their_order(nothing_left_by_a_test):
    """Taken in the wrong order, two of them can stop the app for good, see ``src/core/file_locks.py``."""
    from tests import lock_order

    lock_order.watch_files()
    before = len(lock_order.wrong)
    yield
    found = lock_order.wrong[before:]
    del lock_order.wrong[before:]
    assert not found, found


@pytest.fixture
def real_spacing():
    """The spacing of requests as in the app."""
