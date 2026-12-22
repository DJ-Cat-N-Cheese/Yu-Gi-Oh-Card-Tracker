"""Stand-in sessions for test_scanner_engine. A module of its own, because the process imports it by name."""
import os
import time


class _Reader:
    def close(self):
        pass


class CrashingSession:
    def __init__(self):
        self.reader, self.count = _Reader(), 0

    def add_frame(self, image, meta):
        from src.services.scanner.core.session import Event
        if meta.capture_id == "crash":
            os._exit(3)
        if meta.capture_id == "hang":
            time.sleep(60)
        if meta.capture_id == "fail":
            raise RuntimeError("one bad picture")
        if meta.capture_id == "invalid":
            raise ValueError("picture too small")
        self.count += 1
        reason = os.environ.get("OMP_NUM_THREADS") if meta.capture_id == "threads" else str(self.count)
        return [Event("frame", meta.capture_id, item_id=str(os.getpid()), reason=reason)]

    def state(self):
        return self.count

    def restore(self, state):
        self.count = state

    def forget(self, item_id):
        pass

    def clear(self):
        pass


def crashing(cards, images_dir, network_dir):
    return CrashingSession()


def unavailable(cards, images_dir, network_dir):
    from src.services.scanner.core.readers import ReaderUnavailable
    raise ReaderUnavailable("reader_missing", "No reader here.")


def real(cards, images_dir, network_dir):
    from src.services.scanner.core.catalog import CoreCatalog
    from src.services.scanner.core.session import ScanSession
    from test_scanner_core import LANTERN, ScriptedReader

    reader = ScriptedReader()
    reader.show("Lantern Keeper Ondra", LANTERN, "TSTA-EN001")
    return ScanSession(CoreCatalog(cards), reader, images_dir)
