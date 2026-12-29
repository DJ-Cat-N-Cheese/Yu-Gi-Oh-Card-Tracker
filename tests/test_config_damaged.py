"""A settings file that is there but cannot be read is never replaced, and never opens the first sign-in."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from src.core.config import ConfigManager

ROOT = Path(__file__).resolve().parents[1]
DAMAGED = [b'{"auth_username": "owner", "auth_password_h', b"", b"[1, 2]", b"null", b"\xff\xfe\x00",
           b'{"auth_username": "owner", "auth_password_hash": null}', b'{"auth_username": 5, "auth_password_hash": "x"}']


@pytest.mark.parametrize("content", DAMAGED)
def test_a_damaged_file_stops_the_start_and_stays(tmp_path, content):
    path = tmp_path / "config.json"
    path.write_bytes(content)
    with pytest.raises(SystemExit) as stopped:
        ConfigManager(str(path))
    assert str(path) in str(stopped.value) and "move it aside" in str(stopped.value)
    assert path.read_bytes() == content and os.listdir(tmp_path) == ["config.json"]


def test_a_link_to_a_file_that_is_away_stops_the_start(tmp_path):
    path = tmp_path / "config.json"
    path.symlink_to(tmp_path / "away.json")
    with pytest.raises(SystemExit):
        ConfigManager(str(path))
    assert path.is_symlink()


def test_no_file_and_an_older_file_start_as_before(tmp_path):
    assert ConfigManager(str(tmp_path / "config.json")).get_auth_username() == "admin"
    (tmp_path / "old.json").write_text(json.dumps({"language": "de"}))
    old = ConfigManager(str(tmp_path / "old.json"))
    assert old.get_language() == "de" and old.get_auth_username() == "admin"


@pytest.mark.parametrize("command", [["main.py", "--no-browser", "--port", "0"], ["-m", "src.cli", "openapi"]])
def test_the_program_says_so_in_one_line(tmp_path, command):
    (tmp_path / "config.json").write_bytes(DAMAGED[0])
    command = [str(ROOT / part) if part == "main.py" else part for part in command]
    done = subprocess.run([sys.executable, *command], cwd=tmp_path, env={**os.environ, "PYTHONPATH": str(ROOT)},
                          capture_output=True, text=True, timeout=120)
    said = [line for line in done.stderr.splitlines() if "config.json" in line]
    assert done.returncode != 0 and len(said) == 1 and "Traceback" not in done.stderr, done.stderr
    if "--no-browser" in command:  # the packaged app for Windows may have no console that stays: the log says it too
        written = (tmp_path / "logs" / "app.log").read_text(encoding="utf-8")
        assert written.count("\n") == 1 and said[0] in written and "owner" not in written, written
    assert (tmp_path / "config.json").read_bytes() == DAMAGED[0]


def test_a_file_saved_with_a_byte_order_mark_is_read_and_written_without(tmp_path):
    path = tmp_path / "config.json"
    path.write_bytes(b"\xef\xbb\xbf" + json.dumps({"language": "de"}).encode())
    config = ConfigManager(str(path))
    assert config.get_language() == "de"
    config.save_config()
    assert path.read_bytes().startswith(b"{")
