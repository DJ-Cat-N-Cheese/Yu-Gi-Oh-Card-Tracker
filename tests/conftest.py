import os
import shutil
import sys
import tempfile


def pytest_configure(config):
    """Isolate test CWD into a temp directory so tests never mutate repo data/ or config.json."""
    repo_root = str(config.rootpath)
    if repo_root not in sys.path:
        sys.path.insert(0, repo_root)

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
