"""Get the small print network onto this computer, without holding up scanning.

The network is optional. It is made here from the recognition weights that
docTR's makers offer for download. Their project states no licence for these
weights, so they are neither in this repository nor in any package of it.
"""
import contextlib
import hashlib
import importlib.util
import json
import logging
import multiprocessing
import os
import re
import threading
import time
from pathlib import Path
from typing import Callable, Dict, Optional

logger = logging.getLogger(__name__)

# docTR itself compares only the first eight digits and falls back to an unencrypted download, so the whole checksum
# is compared before a file is opened. 63 MB and 102 MB.
_WEIGHTS = {
    "crnn_vgg16_bn": "0417f3511f5c75369bdcbe06539853b9c2d170aa3baceb2acc454c775ddac087",
    "db_resnet50": "79bd7d702506703b89cf11afa42d12aebf5cf25c3618e6ffd5f85772240ca483",
}
_RELEASES = "https://github.com/mindee/doctr/releases/download/"


class NetworkUnavailable(RuntimeError):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason        # not_installed, download_failed, checksum, failed


def _checksum(path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as file:
        while block := file.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()


def weights(name: str, url: str) -> str:
    """The file with docTR's weights, downloaded once. Its checksum is right, or this raises ``NetworkUnavailable``.

    The address docTR knows only leads on to the release page of its makers. Where that address does not answer, the
    file is fetched from the release page itself.
    """
    from doctr.utils.data import download_from_url

    place = re.search(r"[?&]id=([^&]+)", url)
    reason = "download_failed"
    for address in (url, place and _RELEASES + place[1]):
        try:
            path = address and str(download_from_url(address, cache_subdir="models"))
            if path and _checksum(path) == _WEIGHTS[name]:
                return path
            reason = "checksum" if path else reason
        except ValueError:
            reason = "checksum"
        except OSError as error:
            logger.warning("%s not downloaded (%s: %s)", name, type(error).__name__, error)
    raise NetworkUnavailable(reason)


def convert(folder: str) -> None:
    """Download docTR's weights if needed and convert them. Needs torch and about 700 MB of memory for a moment."""
    from .small_print import GlyphNet

    if importlib.util.find_spec("torch") is None or importlib.util.find_spec("doctr") is None:
        raise NetworkUnavailable("not_installed")
    import torch
    from doctr.models.recognition.crnn import pytorch as crnn

    settings = crnn.default_cfgs["crnn_vgg16_bn"]
    path = weights("crnn_vgg16_bn", settings["url"])

    network = crnn.crnn_vgg16_bn(pretrained=False, pretrained_backbone=False)
    network.load_state_dict(torch.load(path, map_location="cpu", weights_only=True))
    network.eval()

    class Plain(torch.nn.Module):
        def __init__(self, inner):
            super().__init__()
            self.inner = inner

        def forward(self, picture):
            features = self.inner.feat_extractor(picture)
            channels, height, width = features.shape[1:]
            features = features.reshape(-1, height * channels, width).transpose(1, 2)
            return self.inner.linear(self.inner.decoder(features)[0])

    target = Path(folder)
    target.mkdir(parents=True, exist_ok=True)
    part = target / f"glyphs.{os.getpid()}.part"
    try:
        torch.onnx.export(Plain(network), torch.zeros(1, 3, 32, GlyphNet.WIDTH), str(part),
                          input_names=["picture"], output_names=["letters"], opset_version=13, dynamo=False)
        info = dict(vocabulary=settings["vocab"], mean=list(settings["mean"]), std=list(settings["std"]),
                    source="doctr", sha256=_checksum(part))
        # The description goes last: without it the network does not count as present.
        Path(target, "glyphs.json").unlink(missing_ok=True)
        os.replace(part, target / "glyphs.onnx")
        note = target / f"glyphs.{os.getpid()}.json.part"
        note.write_text(json.dumps(info), encoding="utf-8")
        os.replace(note, target / "glyphs.json")
    finally:
        part.unlink(missing_ok=True)


def _run(pipe, folder, work) -> None:
    try:
        if hasattr(os, "nice"):
            with contextlib.suppress(OSError):  # macOS refuses it if the app has the lowest priority already
                os.nice(10)
        work(folder)
        pipe.send(None)
    except NetworkUnavailable as error:
        pipe.send(error.reason)
    except Exception as error:
        logger.warning("Small print network not prepared (%s)", type(error).__name__)
        pipe.send("failed")


class NetworkSetup:
    """``state`` is ``unknown``, ``preparing``, ``ready`` or ``missing`` (then with a ``reason``)."""
    RETRY_SECONDS = 6 * 3600.

    def __init__(self, folder: str, on_change: Callable[[], None] = lambda: None, *,
                 timeout: float = 900., work: Callable[[str], None] = convert):
        self.folder, self._on_change, self._timeout, self._work = folder, on_change, timeout, work
        self.state, self.reason = "unknown", None
        self._lock = threading.Lock()
        self._tried: Optional[float] = None

    def details(self) -> Dict[str, Optional[str]]:
        source = None
        if self.state == "ready":
            try:
                source = json.loads(Path(self.folder, "glyphs.json").read_text(encoding="utf-8")).get("source")
            except (OSError, ValueError):
                pass
        return dict(state=self.state, reason=self.reason, source=source)

    def found(self, usable: bool) -> None:
        """What the recognition process saw at its start. Starts the preparation when there is nothing usable."""
        with self._lock:
            if usable:
                self.state, self.reason = "ready", None
                return
            if self.state == "preparing" or (self._tried is not None
                                             and time.monotonic() - self._tried < self.RETRY_SECONDS):
                return
            self._tried = time.monotonic()
            self.state, self.reason = "preparing", None
            threading.Thread(target=self._prepare, name="scanner-network", daemon=True).start()

    def _prepare(self) -> None:
        context = multiprocessing.get_context("spawn")
        pipe, child = context.Pipe(duplex=False)
        process = context.Process(target=_run, args=(child, self.folder, self._work), name="scanner-network",
                                  daemon=True)
        try:
            process.start()
            child.close()
            reason = pipe.recv() if pipe.poll(self._timeout) else "failed"
        except (EOFError, OSError):
            reason = "failed"
        finally:
            if process.pid:
                process.join(2.)
                if process.is_alive():
                    process.kill()
                    process.join(5.)
            pipe.close()
        with self._lock:
            self.state, self.reason = ("missing", reason) if reason else ("ready", None)
        try:
            self._on_change()
        except Exception:
            logger.exception("Scanner network listener failed")
