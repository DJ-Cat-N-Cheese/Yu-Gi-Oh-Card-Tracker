"""The server for the browser tests: real routes and pages, fictional data in a temporary folder, no internet.

Started by playwright.config.ts on WEB_TEST_PORT (8110) after ``vite build --mode e2e``.
"""

import os
import sys
import tempfile
from pathlib import Path

from fastapi.routing import APIRoute

WEB = Path(__file__).resolve().parent.parent
HOST, PORT = "127.0.0.1", int(os.environ.get("WEB_TEST_PORT") or 8110)


async def _offline() -> None:
    """Instead of the start step that would download the card catalog."""


def _keep_edits(file: str, quantity: int, interrupted: bool = False, condition: str = "") -> str:
    """What the app leaves behind if it stops and cannot save: the first stack of ``file`` with another number."""
    from src.core.persistence import persistence
    from src.services import unsaved_edits

    edited = persistence.load_collection(file)
    entry = edited.cards[0].variants[0].entries[0]
    entry.quantity, entry.condition = quantity, condition or entry.condition
    name = unsaved_edits.keep(persistence, edited, file)
    if interrupted:
        path = Path(persistence.data_dir) / name
        path.rename(path.with_name(name.replace(".unsaved", ".saving.unsaved")))
    return name


def main() -> None:
    for name in [name for name in os.environ if name.startswith("OPENYUGI_")]:
        del os.environ[name]
    os.environ["OPENYUGI_AUTO_UPDATES"] = "off"  # nothing is fetched from the internet
    sys.path.insert(0, str(WEB.parent))
    with tempfile.TemporaryDirectory(prefix="openyugi-e2e-") as folder:
        os.chdir(folder)  # data/ and config.json are relative to the working directory
        from demo import write_demo_data

        write_demo_data(Path(folder) / "data", int(os.environ.get("DEMO_CARDS", "300")))
        from werkzeug.security import generate_password_hash

        from src.core.config import config_manager
        from src.services.api_key_service import FailedAttemptLimiter
        from src.services.scanner.field_preview import preview
        from src.services.ygo_api import ygo_service
        from src.web import pages, sessions, shutdown
        from src.web.server import GracefulServer, server_config
        from src.web.app import create_app
        from scan.stand_in import install

        install()  # recognises the drawn cards of the scan tests, without the scanner and its models

        preview.directory = Path(folder) / "camera"  # never the private folder of the person at this computer
        preview.latest = preview.directory / "latest.json"
        preview.directory.mkdir(mode=0o700)
        pages.DIST_DIR = WEB / ".e2e-dist"
        ygo_service.start_overlay_migration = _offline
        # All tests share one address; the limit itself is tested in tests/test_web_sessions.py.
        sessions.login_limiter = FailedAttemptLimiter(max_failures=1000)
        config_manager.set_auth_credentials("admin", generate_password_hash("fictional-password", method="scrypt"))
        shutdown.GRACE_SECONDS = 1.0
        app = create_app()
        app.router.routes.insert(0, APIRoute("/e2e/keep-edits", _keep_edits, methods=["POST"]))
        GracefulServer(server_config(app, host=HOST, port=PORT, log_level="warning")).run()
        os.chdir("/")


if __name__ == "__main__":
    main()
