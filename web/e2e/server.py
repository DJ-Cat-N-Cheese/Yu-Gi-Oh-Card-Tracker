"""The server for the browser tests: real routes and pages, fictional data in a temporary folder, no internet.

Started by playwright.config.ts on WEB_TEST_PORT (8110) after ``vite build --mode e2e``.
"""

import os
import sys
import tempfile
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent
HOST, PORT = "127.0.0.1", int(os.environ.get("WEB_TEST_PORT") or 8110)


async def _offline() -> None:
    """Instead of the start step that would download the card catalog."""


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
        from src.services.ygo_api import ygo_service
        from src.web import pages, sessions, shutdown
        from src.web.server import GracefulServer, server_config
        from src.web.app import create_app
        from scan.stand_in import install

        install()  # recognises the drawn cards of the scan tests, without the scanner and its models

        pages.DIST_DIR = WEB / ".e2e-dist"
        ygo_service.start_overlay_migration = _offline
        # All tests share one address; the limit itself is tested in tests/test_web_sessions.py.
        sessions.login_limiter = FailedAttemptLimiter(max_failures=1000)
        config_manager.set_auth_credentials("admin", generate_password_hash("fictional-password", method="scrypt"))
        shutdown.GRACE_SECONDS = 1.0
        GracefulServer(server_config(create_app(), host=HOST, port=PORT, log_level="warning")).run()
        os.chdir("/")


if __name__ == "__main__":
    main()
