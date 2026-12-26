"""Check the package test against the same child entry points that the frozen program uses."""

import sys
from pathlib import Path

from tools.check_build import check_pdf


def test_the_build_check_can_read_a_pdf(tmp_path):
    check_pdf([sys.executable, str(Path(__file__).resolve().parents[1] / "main.py")], str(tmp_path))


def test_desktop_builds_run_only_upstream_on_main_and_its_pull_requests_or_by_hand():
    import yaml

    folder = Path(__file__).resolve().parents[1] / ".github" / "workflows"
    for system in ("linux", "macos", "windows"):
        source = (folder / f"build_{system}.yml").read_text(encoding="utf-8")
        workflow = yaml.load(source, Loader=yaml.BaseLoader)  # keep the key "on" as text
        assert workflow["on"] == {
            "pull_request": {"branches": ["main"]},
            "push": {"branches": ["main"]},
            "workflow_dispatch": "",
        }
        assert workflow["permissions"] == {"contents": "read"}
        assert "secrets." not in source
        assert workflow["concurrency"]["cancel-in-progress"] == "true"
        assert "github.event.pull_request.number" in workflow["concurrency"]["group"]
        job = workflow["jobs"]["build"]
        assert job["if"] == "github.repository == 'DJ-Cat-N-Cheese/Yu-Gi-Oh-Card-Tracker'"
        assert job["steps"][0]["with"]["persist-credentials"] == "false"
        assert job["steps"][-1]["with"]["retention-days"] == "${{ github.event_name == 'pull_request' && 3 || 14 }}"
