"""A language model on this computer: its files, and the program that runs it.

The program is ``llama-server`` of llama.cpp (MIT), as its makers build it, and the model Qwen3-VL 2B (Apache 2.0) from its
makers. Both are fetched from there when somebody asks for them, in fixed versions, compared with their checksums before
use, and are no part of this app. The program listens on this computer only, on a port and with a key of its own, and ends
with the app, also if that is killed.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import http.client
import json
import logging
import multiprocessing
import os
import platform
import queue
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import threading
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Generator, List, Optional, Tuple

import requests

logger = logging.getLogger(__name__)

_PROGRAM = "https://github.com/ggml-org/llama.cpp/releases/download/b13368/llama-b13368-bin-"
_MODEL = "https://huggingface.co/Qwen/Qwen3-VL-2B-Instruct-GGUF/resolve/52d6c8ffea26cc873ac5ad116f8631268d7eb503/"
SPARE = 1_000_000_000  # bytes that stay free on the disk


@dataclass(frozen=True)
class Download:
    url: str
    size: int
    sha256: str

    @property
    def name(self) -> str:
        return self.url.rsplit("/", 1)[1]


MODEL = Download(_MODEL + "Qwen3VL-2B-Instruct-Q4_K_M.gguf", 1_107_409_952, "089d75c52f4b7ffc56ba998ffc50aae89fcafc755f9e7208aacca281dca6c2ae")
EYES = Download(_MODEL + "mmproj-Qwen3VL-2B-Instruct-Q8_0.gguf", 445_053_216, "f9a68fabba69c3b81e153367b2c7521030b0fa8bb0de400c9599c8e6725f9c82")
# The builds for the processor alone run on every computer of the kind; that for the Mac uses its graphics by itself.
PROGRAMS: Dict[Tuple[str, str], Download] = {
    ("Darwin", "arm64"): Download(_PROGRAM + "macos-arm64.tar.gz", 17_629_551, "615d610946ca893197d29d6fe4fced29db4a65aafc06c6883617902cdf8b066c"),
    ("Windows", "x86_64"): Download(_PROGRAM + "win-cpu-x64.zip", 27_446_602, "6ddc1b22f4d41c191097cb1474e6ccc64d76f006c2b178cb04c61e64cddc103f"),
    ("Linux", "x86_64"): Download(_PROGRAM + "ubuntu-x64.tar.gz", 24_501_903, "20bc773e5520fd593df1cd7f51d9845f4b7e565296fbda940db739727358ba83"),
}


def program_here() -> Optional[Download]:
    """The program for this computer, or ``None``: its makers offer none that is ready to run here."""
    machine = {"amd64": "x86_64", "aarch64": "arm64"}.get(platform.machine().lower(), platform.machine().lower())
    return PROGRAMS.get((platform.system(), machine))


class Cancelled(Exception):
    pass


class DownloadFailed(RuntimeError):
    """With a sentence for people."""


class FilesChanged(RuntimeError):
    """A file is not the one that was downloaded. It was deleted."""


def _asked(wanted: Download, headers: Dict[str, str], cancelled: threading.Event) -> Generator[Any, None, None]:
    """The status of the answer, then its blocks. It is asked in a thread of its own: a source that sends nothing holds up
    that one, for up to a minute, and not whoever cancels."""
    got: "queue.Queue[Any]" = queue.Queue(4)
    over = threading.Event()  # nobody waits for more

    def put(item: Any) -> None:
        while not over.is_set():
            with contextlib.suppress(queue.Full):
                return got.put(item, timeout=0.2)

    def read() -> None:
        try:
            with requests.get(wanted.url, stream=True, timeout=(15, 60), headers=headers) as answer:
                answer.raise_for_status()
                put(answer.status_code)
                for block in answer.iter_content(1 << 20):
                    if over.is_set():
                        return
                    put(block)
            put(None)
        except Exception as error:
            put(error)

    threading.Thread(target=read, name="second-look-source", daemon=True).start()
    try:
        while True:
            if cancelled.is_set():
                raise Cancelled
            try:
                item = got.get(timeout=0.2)
            except queue.Empty:
                continue
            if item is None:
                return
            if isinstance(item, Exception):
                raise item
            yield item
    finally:
        over.set()


class ModelFiles:
    """The two files of the model and the packed program in one folder. They are compared with their checksums after the
    download and before every start, and the program is unpacked anew each time: nothing else is ever run."""

    def __init__(self, folder: str, program: Optional[Download] = None, model: Tuple[Download, ...] = (MODEL, EYES)) -> None:
        self.folder, self.program, self.model = Path(folder), program or program_here(), model

    @property
    def total(self) -> int:
        return sum(one.size for one in (*self.model, self.program) if one)

    @property
    def server(self) -> Path:
        return self.folder / "program" / ("llama-server.exe" if self.program and self.program.name.endswith(".zip") else "llama-server")

    def ready(self) -> bool:
        """Whether everything was downloaded, by the sizes."""
        try:
            return self.program is not None and all((self.folder / one.name).stat().st_size == one.size for one in (*self.model, self.program))
        except OSError:
            return False

    def unpack(self, cancelled: threading.Event) -> None:
        """Before a start: a second for the checksums of 1.6 GB. ``FilesChanged``: download again."""
        assert self.program is not None
        changed = [one for one in (*self.model, self.program) if not self._right(self.folder / one.name, one, cancelled)]
        for one in changed:
            (self.folder / one.name).unlink(missing_ok=True)
        if changed:
            raise FilesChanged(", ".join(one.name for one in changed))
        self._unpack(self.folder / self.program.name)

    @staticmethod
    def _right(path: Path, wanted: Download, cancelled: threading.Event) -> bool:
        digest = hashlib.sha256()
        with open(path, "rb") as file:
            while block := file.read(1 << 20):
                if cancelled.is_set():
                    raise Cancelled
                digest.update(block)
        return digest.hexdigest() == wanted.sha256

    def there(self) -> bool:
        """Whether anything of it takes up room, also half a download."""
        return self.folder.is_dir()

    def fetch(self, progress: Callable[[int], None], cancelled: threading.Event) -> None:
        """Download what is missing. A download that broke off goes on where it was."""
        if self.program is None:
            raise DownloadFailed("It is not available for this computer.")
        self.folder.mkdir(parents=True, exist_ok=True)
        try:
            missing = self.total - sum(path.stat().st_size for path in self.folder.iterdir() if path.is_file())
            if shutil.disk_usage(self.folder).free < missing + SPARE:
                raise DownloadFailed(f"There is not enough free disk space. {(missing + SPARE) / 1e9:.1f} GB must be free.")
            done = 0
            for one in (*self.model, self.program):
                self._one(one, lambda now, before=done: progress(before + now), cancelled)
                done += one.size
                progress(done)
        except requests.RequestException as error:
            logger.warning("Download of the second look broke off (%s)", type(error).__name__)
            raise DownloadFailed("The download broke off. Is this computer online?") from error
        except OSError as error:
            logger.warning("Files of the second look not written (%s)", error)
            raise DownloadFailed("The files could not be written to the disk.") from error

    def _one(self, wanted: Download, progress: Callable[[int], None], cancelled: threading.Event) -> None:
        target = self.folder / wanted.name
        if target.is_file():
            if self._right(target, wanted, cancelled):
                return
            target.unlink()
        part = target.with_name(target.name + ".part")
        have = part.stat().st_size if part.is_file() else 0
        if have > wanted.size:
            have = 0
        if have < wanted.size:
            headers = {"User-Agent": "OpenYuGi", **({"Range": f"bytes={have}-"} if have else {})}
            with contextlib.closing(_asked(wanted, headers, cancelled)) as answer:
                have = have if next(answer) == 206 else 0
                with open(part, "ab" if have else "wb") as file:
                    for block in answer:
                        file.write(block)
                        have += len(block)
                        progress(have)
                        if have > wanted.size:
                            break
        if not self._right(part, wanted, cancelled):
            part.unlink()
            raise DownloadFailed(f"{wanted.name} did not arrive as its makers published it. Try again.")
        os.replace(part, target)

    def _unpack(self, archive: Path) -> None:
        """The program and its libraries, without folders and without its other tools. By hand, because ``extractall`` is
        safe only in newer versions of Python: only names without a folder, and links only to such names."""
        def wanted(path: str) -> str:
            name = path.replace("\\", "/").rsplit("/", 1)[-1]
            return name if name in ("llama-server", "llama-server.exe") or name.startswith(("lib", "LICENSE")) or name.endswith(".dll") else ""

        part = self.folder / "program.part"
        shutil.rmtree(part, ignore_errors=True)
        part.mkdir()
        if archive.name.endswith(".zip"):
            with zipfile.ZipFile(archive) as bundle:
                for info in bundle.infolist():
                    if name := wanted(info.filename):
                        with bundle.open(info) as source, open(part / name, "wb") as target:
                            shutil.copyfileobj(source, target)
        else:
            with tarfile.open(archive) as bundle:
                for member in bundle:
                    name = wanted(member.name)
                    if name and member.issym() and wanted(member.linkname) == member.linkname:
                        os.symlink(member.linkname, part / name)
                    elif name and member.isfile():
                        source = bundle.extractfile(member)
                        assert source is not None
                        with source, open(part / name, "xb") as target:
                            shutil.copyfileobj(source, target)
                        (part / name).chmod(0o755)
        shutil.rmtree(self.server.parent, ignore_errors=True)
        os.replace(part, self.server.parent)

    def delete(self) -> None:
        shutil.rmtree(self.folder)


class ModelFailed(RuntimeError):
    """It did not start, or did not answer in time."""


def _keep(pipe: Any, command: List[str], environment: Dict[str, str]) -> None:
    """Runs the program as long as the app has the other end of ``pipe``, and with low priority. In a process of its own,
    because nothing else notices on every system that the app was killed."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    ended = threading.Event()
    # How Python ends it with the app. Only noted: an exit from here could break off the ``finally`` below before the kill.
    signal.signal(signal.SIGTERM, lambda *_: ended.set())
    options: Dict[str, Any] = {}
    if sys.platform == "win32":
        options["creationflags"] = subprocess.BELOW_NORMAL_PRIORITY_CLASS | subprocess.CREATE_NO_WINDOW
    else:
        with contextlib.suppress(OSError):  # refused where it is low already
            os.nice(10)
    try:
        program = subprocess.Popen(command, env={**os.environ, **environment}, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, **options)
    except OSError as error:
        logger.warning("The local model cannot run (%s)", error)
        return
    try:
        while program.poll() is None and not ended.is_set() and not pipe.poll(0.5):
            pass
    except (EOFError, OSError):
        pass
    finally:
        program.kill()
        program.wait()


class Model:
    """The running program. Start it, ask it, stop it; a stopped one is not started again."""

    START = 90.0
    LIMIT = 20.0  # seconds for one question

    def __init__(self, files: ModelFiles) -> None:
        self._files, self._key = files, secrets.token_hex(16)
        self._keeper: Any = None
        self._pipe: Any = None
        self._port = 0
        self._stopped = threading.Event()

    def command(self, port: int) -> List[str]:
        model, eyes = (str((self._files.folder / one.name).resolve()) for one in self._files.model)
        # One question at a time, each far below 2048 pieces of text. Without the memory of earlier questions, which grew by
        # 2.5 GB over 30 cards, it stays at 1 GB beside the 1.5 GB of the model itself, with the same answers.
        return [str(self._files.server.resolve()), "--model", model, "--mmproj", eyes, "--host", "127.0.0.1", "--port", str(port), "--offline",
                "--ctx-size", "2048", "--cache-ram", "0", "--image-max-tokens", "512", "--parallel", "1",
                "--threads", str(max(1, (os.cpu_count() or 2) // 2)), "--no-webui"]

    def start(self) -> None:
        """``ModelFailed``, or ``FilesChanged`` and nothing was run."""
        try:
            self._files.unpack(self._stopped)
        except (Cancelled, OSError, tarfile.TarError, zipfile.BadZipFile) as error:
            raise ModelFailed(type(error).__name__) from error
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            self._port = free.getsockname()[1]
        context = multiprocessing.get_context("spawn")
        self._pipe, child = context.Pipe()
        self._keeper = context.Process(target=_keep, args=(child, self.command(self._port), {"LLAMA_API_KEY": self._key}), name="second-look", daemon=True)
        self._keeper.start()
        child.close()
        end = time.monotonic() + self.START
        while time.monotonic() < end and self._keeper.is_alive() and not self._stopped.is_set():
            try:
                if self._request("GET", "/health", None, 2.0)[0] == 200:
                    return
            except (OSError, http.client.HTTPException):
                pass
            self._stopped.wait(0.2)
        self.stop()
        raise ModelFailed("start")

    def ask(self, picture: bytes, question: str, most_words: int) -> str:
        body = {"temperature": 0, "max_tokens": most_words, "cache_prompt": True, "chat_template_kwargs": {"enable_thinking": False},
                "messages": [{"role": "user", "content": [
                    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(picture).decode()}},
                    {"type": "text", "text": question}]}]}
        try:
            status, answer = self._request("POST", "/v1/chat/completions", body, self.LIMIT)
            if status != 200:
                raise ModelFailed(f"status {status}")
            return str(json.loads(answer)["choices"][0]["message"]["content"] or "")
        except (OSError, http.client.HTTPException, ValueError, KeyError, IndexError, TypeError) as error:
            raise ModelFailed(type(error).__name__) from error

    def _request(self, method: str, path: str, body: Any, limit: float) -> Tuple[int, bytes]:
        connection = http.client.HTTPConnection("127.0.0.1", self._port, timeout=limit)  # never by way of a proxy
        try:
            connection.request(method, path, json.dumps(body) if body else None,
                               {"Authorization": f"Bearer {self._key}", "Content-Type": "application/json"})
            answer = connection.getresponse()
            return answer.status, answer.read()
        finally:
            connection.close()

    def stop(self) -> None:
        """At once, from any thread, also while it starts or answers."""
        self._stopped.set()
        if self._pipe is not None:
            self._pipe.close()  # the keeper ends the program, and itself
        if self._keeper is not None and self._keeper.pid:
            self._keeper.join(5.0)
