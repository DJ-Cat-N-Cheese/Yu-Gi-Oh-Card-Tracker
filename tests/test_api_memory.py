"""Low Memory mode on /api/v1/settings/memory: what the app found, choosing the mode, scopes."""

import json
import sys

import pytest

from tests.api_coverage_helpers import build_env, client, env, history  # noqa: F401

from src.core import config as app_config_module
from src.core.config import ConfigManager
from src.services import memory_budget


@pytest.fixture
def settings_files(tmp_path, monkeypatch):
    manager = ConfigManager(str(tmp_path / "config.json"))
    monkeypatch.setattr(app_config_module, "config_manager", manager)
    return manager


def test_the_status_names_the_limits_the_mode_and_the_jobs(client, settings_files, monkeypatch):  # noqa: F811
    monkeypatch.setattr(memory_budget, "limits", lambda: memory_budget.Limits(4 * 1024 ** 3, 2.0))
    body = client.get("/api/v1/settings/memory").json()
    assert body["mode"] == "auto" and body["low_memory"] is True  # 4 GB: on by itself
    assert body["memory_limit_mb"] == 4096 and body["cpus"] == 2.0 and body["heavy_limit"] == 1
    assert body["running"] == []
    assert body["server_mb"] > 0 if sys.platform.startswith("linux") else body["server_mb"] is None  # from /proc


def test_choosing_the_mode_is_saved_and_in_the_history(client, settings_files, monkeypatch):  # noqa: F811
    monkeypatch.setattr(memory_budget, "limits", lambda: memory_budget.Limits(32 * 1024 ** 3, 8.0))
    assert client.get("/api/v1/settings/memory").json()["low_memory"] is False  # 32 GB: off by itself
    body = client.patch("/api/v1/settings/memory", json={"mode": "on"}).json()
    assert body["mode"] == "on" and body["low_memory"] is True and body["heavy_limit"] == 1
    assert json.loads(open(settings_files.config_file).read())["low_memory_mode"] == "on"
    assert {"low_memory_mode": "on"} in [e.get("after") for e in history("settings")]
    for wrong in ({"mode": "sometimes"}, {}, {"mode": "on", "other": 1}):
        assert client.patch("/api/v1/settings/memory", json=wrong).status_code == 422, wrong
    assert client.patch("/api/v1/settings/memory", json={"mode": "auto"}).json()["low_memory"] is False
