"""Start OpenYuGi: ``python main.py [--host H] [--port P] [--no-browser]``."""

import sys

if __name__ == "__main__" and sys.argv[1:2] == ["--read-pdf"]:
    # The packaged app starts itself to read a PDF (src/services/import_drafts/pdf.py). Before every other import.
    from src.services.import_drafts import pdf_child

    pdf_child.run(sys.argv[2:])
    sys.exit()

if __name__ == "__main__" and sys.argv[1:2] == ["--read-price-archive"]:
    from src.services import price_archive_child

    price_archive_child.run()
    sys.exit()

if __name__ == "__main__" and sys.argv[1:2] == ["--restore-waiting"]:
    # Started by the process below, which has not read any data yet.
    from src.core import waiting_restore

    waiting_restore.main(sys.argv[2:])
    sys.exit()

import argparse
import multiprocessing
import os
import threading
import webbrowser

# Ensure src is in the python path
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from src.core import waiting_restore  # noqa: E402

waiting_restore.before_start(__file__)  # before anything of the app reads the data

from src.core.logging_setup import setup_logging  # noqa: E402
from src.web.app import create_app  # noqa: E402
from src.web.data_guard import data_guard  # noqa: E402
from src.web.server import GracefulServer, server_config  # noqa: E402

DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 8080

app = create_app()


class Server(GracefulServer):
    """Opens the browser once the server really accepts connections."""

    open_url: str | None = None

    async def startup(self, sockets=None) -> None:
        await super().startup(sockets=sockets)
        if self.started and self.open_url:
            threading.Thread(target=webbrowser.open, args=(self.open_url,), daemon=True).start()


def on_a_desktop() -> bool:
    """Whether there is a screen to open a browser on (not over SSH, not on a headless server)."""
    if os.environ.get("SSH_CONNECTION") or os.environ.get("CI"):
        return False
    if sys.platform.startswith("linux"):
        return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    return True


def parse_options(arguments: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="OpenYuGi server")
    parser.add_argument("--host", default=os.environ.get("OPENYUGI_HOST") or DEFAULT_HOST,
                        help="address to listen on (OPENYUGI_HOST; default: %(default)s, the whole network)")
    parser.add_argument("--port", type=int, default=os.environ.get("OPENYUGI_PORT") or DEFAULT_PORT,
                        help="port (OPENYUGI_PORT; default: %(default)s)")
    parser.add_argument("--no-browser", action="store_true", help="do not open a browser window at the start")
    return parser.parse_args(arguments)


def main(arguments: list[str] | None = None) -> None:
    options = parse_options(arguments)
    setup_logging()
    server = Server(server_config(app, host=options.host, port=options.port, log_config=None))
    data_guard.can_restart(server.stop_to_start_again)
    if not waiting_restore.was_started_again() and not options.no_browser and on_a_desktop():
        shown = "localhost" if options.host in {"0.0.0.0", "::"} else options.host
        server.open_url = f"http://{shown}:{options.port}"
    print(f"OpenYuGi listens on http://{options.host}:{options.port}", flush=True)
    try:
        server.run()
    except KeyboardInterrupt:  # Ctrl+C, after a clean stop
        return
    if server.start_again:
        waiting_restore.start_again()


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
