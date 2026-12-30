"""Start OpenYuGi: ``python main.py [--host H] [--port P] [--no-browser]``."""

import sys

if __name__ == "__main__" and sys.argv[1:] == ["--check-scanner"]:
    # Exercise the actual packaged scanner, before opening any settings or collections.
    from tools.check_build import check_scanner

    check_scanner()
    sys.exit()

if __name__ == "__main__" and sys.argv[1:2] == ["--read-pdf"]:
    # The packaged app starts itself to read a PDF (src/services/import_drafts/pdf.py). Before every other import.
    from src.services.import_drafts import pdf_child

    pdf_child.run(sys.argv[2:])
    sys.exit()

if __name__ == "__main__" and sys.argv[1:2] == ["--read-price-page"]:
    from src.services import price_page  # the same for a saved page of Cardmarket

    price_page.serve()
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
import logging
import platform
import os
import socket
import threading
import time
import webbrowser

# Ensure src is in the python path
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from src.core import waiting_restore  # noqa: E402

DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 8080


def parse_options(arguments: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="OpenYuGi server")
    parser.add_argument("--host", default=os.environ.get("OPENYUGI_HOST") or DEFAULT_HOST,
                        help="address to listen on (OPENYUGI_HOST; default: %(default)s, the whole network)")
    parser.add_argument("--port", type=int, default=os.environ.get("OPENYUGI_PORT") or DEFAULT_PORT,
                        help="port (OPENYUGI_PORT; default: %(default)s)")
    parser.add_argument("--no-browser", action="store_true", help="do not open a browser window at the start")
    return parser.parse_args(arguments)


if __name__ == "__main__":  # before anything of the app reads the data
    multiprocessing.freeze_support()
    _options = parse_options()
    waiting_restore.before_start(__file__, address=(_options.host, _options.port))
elif __name__ != "__mp_main__":  # that is a helper process of a running app
    waiting_restore.before_start(__file__)

# The scanner's process and the like load this file again (as ``__mp_main__``). They need none of the app, which would
# cost them its memory and seconds at their start.
if __name__ != "__mp_main__":
    from src.services import memory_budget

    memory_budget.configure_allocator()  # before any thread: fewer glibc heaps that keep freed memory

    try:
        from src.core import field_log
        from src.core.logging_setup import note_in_log, setup_logging
        from src.web.app import create_app
        from src.web.data_guard import data_guard
        from src.web.server import GracefulServer, server_config
    except SystemExit as error:  # the settings cannot be read; a console that closes at once does not show why
        note_in_log(str(error))
        raise
    except ModuleNotFoundError as error:
        if (error.name or "").split(".")[0] == "src":
            raise
        # After an update, or the wrong Python environment.
        sys.exit(f"The Python package {error.name} is missing. Run this in the folder of OpenYuGi, then start it again:\n"
                 f"  {sys.executable} -m pip install -r requirements.txt")

    app = create_app()


    class Server(GracefulServer):
        """Opens the browser once the server really accepts connections."""

        open_url: str | None = None

        async def startup(self, sockets=None) -> None:
            await super().startup(sockets=sockets)
            if self.started and self.open_url:
                threading.Thread(target=webbrowser.open, args=(self.open_url,), daemon=True).start()


def on_a_desktop() -> bool:
    """Whether a person at a screen started this (not over SSH, not on a headless server, not launchd or systemd)."""
    if os.environ.get("SSH_CONNECTION") or os.environ.get("CI") or os.getppid() == 1:
        return False
    if sys.platform.startswith("linux"):
        return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    return True


def wait_for_address(host: str, port: int, seconds: float = 10.0) -> None:
    """The one that ran before this may have to let go of the port first. Whoever has it after ``seconds`` keeps it."""
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET) as probe:
            if os.name != "nt":
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind((host, port))
                return
            except OSError:
                time.sleep(0.2)


def main(arguments: list[str] | None = None) -> None:
    options = parse_options(arguments)
    setup_logging()
    field_log.start()
    logging.getLogger(__name__).info("OpenYuGi %s, web %s", field_log.server_version(), field_log.web_build())
    field_log.write("start", web=field_log.web_build(), python=platform.python_version(), system=platform.system())
    server = Server(server_config(app, host=options.host, port=options.port, log_config=None))
    data_guard.can_restart(server.stop_to_start_again)
    again = waiting_restore.was_started_again()
    if again:
        wait_for_address(options.host, options.port)
    if not again and not options.no_browser and on_a_desktop():
        shown = "localhost" if options.host in {"0.0.0.0", "::"} else options.host
        server.open_url = f"http://{shown}:{options.port}"
    print(f"OpenYuGi listens on http://{options.host}:{options.port}", flush=True)
    try:
        server.run()
    except KeyboardInterrupt:  # Ctrl+C, after a clean stop
        return
    finally:
        field_log.stop()  # also writes what is still being counted
    if server.start_again:
        waiting_restore.start_again()


if __name__ == "__main__":
    main()
