"""Start the packaged app once in an empty folder and look whether it really works: ``python tools/check_build.py``.

A build can succeed and still lack a file or a module that is only needed at run time.
"""

import re
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

APP = Path("dist/OpenYuGi/OpenYuGi.exe" if sys.platform == "win32" else "dist/OpenYuGi/OpenYuGi").resolve()
PATIENCE_SECONDS = 180  # the first start of an unsigned app is checked by the system


def small_pdf(text: bytes) -> bytes:
    drawn = b"BT /F1 12 Tf 20 20 Td (" + text + b") Tj ET"
    objects = [b"<</Type /Catalog /Pages 2 0 R>>", b"<</Type /Pages /Kids [3 0 R] /Count 1>>",
               b"<</Type /Page /Parent 2 0 R /MediaBox [0 0 200 50] /Contents 4 0 R /Resources <</Font <</F1 5 0 R>>>>>>",
               b"<</Length %d>> stream\n" % len(drawn) + drawn + b"\nendstream",
               b"<</Type /Font /Subtype /Type1 /BaseFont /Helvetica>>"]
    content, places = b"%PDF-1.4\n", []
    for number, one in enumerate(objects, start=1):
        places.append(len(content))
        content += b"%d 0 obj " % number + one + b" endobj\n"
    table = b"".join(b"%010d 00000 n \n" % place for place in places)
    return (content + b"xref\n0 6\n0000000000 65535 f \n" + table
            + b"trailer <</Size 6 /Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n" % len(content))


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def get(address: str) -> tuple[str, bytes]:
    with urllib.request.urlopen(address, timeout=30) as answer:
        return answer.headers.get_content_type(), answer.read()


def wait_until_it_answers(app: subprocess.Popen, address: str) -> None:
    end = time.monotonic() + PATIENCE_SECONDS
    while True:
        if app.poll() is not None:
            raise SystemExit(f"The app ended by itself with {app.returncode}")
        try:
            get(address)
            return
        except (urllib.error.URLError, ConnectionError, TimeoutError):
            if time.monotonic() > end:
                raise SystemExit("The app did not answer") from None
            time.sleep(0.5)


def check(server: str) -> None:
    kind, page = get(server + "/")
    assert kind == "text/html" and b'id="root"' in page, page[:500]
    files = re.findall(r'(?:src|href)="(/assets/[^"]+)"', page.decode())
    assert files, "the page names no files"
    for file in files:
        kind, content = get(server + file)
        assert content and kind != "text/html", file
    kind, session = get(server + "/api/v1/session")
    assert kind == "application/json" and b"signed_in" in session, session


def main() -> None:
    port = free_port()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        with open(Path(folder, "log.txt"), "wb") as log:
            app = subprocess.Popen([str(APP), "--host", "127.0.0.1", "--port", str(port), "--no-browser"],
                                   cwd=folder, stdout=log, stderr=subprocess.STDOUT)
        try:
            wait_until_it_answers(app, f"http://127.0.0.1:{port}/api/v1/session")
            check(f"http://127.0.0.1:{port}")
        finally:
            app.terminate()
            try:
                app.wait(60)
            except subprocess.TimeoutExpired:
                app.kill()
                app.wait()
            print(Path(folder, "log.txt").read_text(errors="replace")[-5000:])
        # It starts itself to read a PDF.
        reader = subprocess.run([str(APP), "--read-pdf", "10", "1000", str(512 * 1024 ** 2), "60"],
                                cwd=folder, input=small_pdf(b"Azure Dragon"), capture_output=True, timeout=PATIENCE_SECONDS)
        assert b"Azure Dragon" in reader.stdout, reader
    print("The packaged app works")


if __name__ == "__main__":
    main()
