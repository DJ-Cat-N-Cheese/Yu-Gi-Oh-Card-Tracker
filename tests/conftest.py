import os
import shutil
import sys
import tempfile

import pytest


def pytest_configure(config):
    """Isolate test CWD into a temp directory so tests never mutate repo data/ or config.json."""
    repo_root = str(config.rootpath)
    if repo_root not in sys.path:
        sys.path.insert(0, repo_root)

    # Several tests of the old pages replace NiceGUI while they are collected. Loaded first, it is
    # the real one for all others, in any order. Goes away together with the old pages.
    import nicegui  # noqa: F401

    config._openyugi_original_cwd = os.getcwd()
    config._openyugi_isolated_cwd = tempfile.mkdtemp(prefix="openyugi-pytest-")
    os.chdir(config._openyugi_isolated_cwd)


def pytest_unconfigure(config):
    """Restore original working directory and remove the temporary test workspace."""
    original_cwd = getattr(config, "_openyugi_original_cwd", None)
    if original_cwd and os.path.isdir(original_cwd):
        os.chdir(original_cwd)

    isolated_cwd = getattr(config, "_openyugi_isolated_cwd", None)
    if isolated_cwd and os.path.isdir(isolated_cwd):
        shutil.rmtree(isolated_cwd, ignore_errors=True)


@pytest.fixture
def review_ui(monkeypatch):
    """Render real review widgets despite other tests replacing NiceGUI during collection."""
    from types import ModuleType

    for name in ("nicegui", "nicegui.ui", "nicegui.run", "nicegui.events"):
        if name in sys.modules and not isinstance(sys.modules[name], ModuleType):
            monkeypatch.delitem(sys.modules, name)

    from nicegui import run, ui
    from src.ui.components import uncertainty_review

    monkeypatch.setattr(uncertainty_review, "ui", ui)
    monkeypatch.setattr(uncertainty_review, "run", run)
    return ui
