"""Stand-in sessions for test_scanner_engine. A module of its own, because the process imports it by name."""
import json
import os
import time
from types import SimpleNamespace

from src.services.scanner.core.session import Event


class _Reader:
    name = "stand-in"

    def close(self):
        pass


class CrashingSession:
    def __init__(self):
        self.reader, self.net, self.count = _Reader(), None, 0

    def add_frame(self, image, meta):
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

    def unread(self, meta):
        return [Event("frame", meta.capture_id, item_id=str(os.getpid()), accepted=False, reason="not_read")]

    def changes(self):
        return False, {}, self.count

    def known(self):
        return []

    def restore(self, items, rest):
        self.count = rest

    def remember(self, items):
        pass

    def use_network(self, folder):
        self.net = folder
        return True

    def forget(self, item_id, again=False, card_id=None):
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


def network_works(folder):
    os.makedirs(folder, exist_ok=True)
    with open(os.path.join(folder, "glyphs.json"), "w") as file:
        file.write('{"source": "test"}')


def network_download_fails(folder):
    from src.services.scanner.core.network import NetworkUnavailable
    raise NetworkUnavailable("download_failed")


def network_crashes(folder):
    os._exit(1)


HELPER = """
import base64, json, os, sys, time
folder = sys.argv[1]
with open(os.path.join(folder, "started"), "a") as file:
    file.write(f"{os.getpid()}\\n")
for text in sys.stdin:
    while os.path.exists(os.path.join(folder, "hang")):
        time.sleep(.02)
    if os.path.exists(os.path.join(folder, "refuse")):
        print("null", flush=True)
        continue
    print(json.dumps([["TITLE", 1.0, [0, 0, 9, 0, 9, 9, 0, 9], []]]), flush=True)
"""


class ReadingSession(CrashingSession):
    """With the real reader class, but a helper of our own instead of the one of macOS."""

    def __init__(self, folder):
        super().__init__()
        import sys

        from src.services.scanner.core.readers import AppleVisionReader
        script = os.path.join(folder, "helper.py")
        with open(script, "w") as file:
            file.write(HELPER)
        AppleVisionReader.command = staticmethod(lambda _="": [sys.executable, script, folder])
        self.reader = AppleVisionReader(timeout=30., first_timeout=4.)
        self.forgotten = []

    def add_frame(self, image, meta):
        if meta.capture_id == "stuck":                  # the helper works on a picture for ever, and nobody waits
            os.write(self.reader._process.stdin.fileno(), b"x\n")
            time.sleep(60)
        try:
            self.reader.read(image)
        except OSError:
            return self.unread(meta)
        return [Event("frame", meta.capture_id, item_id=",".join(self.forgotten))]

    def prepare(self):
        self.reader.prepare()

    def match_crop(self, crop, card_id, owned, limit):
        raise OSError("the reader does not answer")

    def forget(self, item_id, again=False, card_id=None):
        self.forgotten.append(item_id if card_id is None else f"{item_id}:{card_id}")


class Kept:
    id, picture = "item-1", "straight picture"


class ConfirmingSession(ReadingSession):
    def read_picture(self, image):
        self.reader.read(image)
        return Kept()

    def changes(self):
        return False, {"item-1": Kept()}, self.count

    def confirm_copy(self, item_id):
        return Kept() if item_id == "item-1" else None


def confirming(cards, images_dir, network_dir):
    return ConfirmingSession(images_dir)


def reading(cards, images_dir, network_dir):
    return ReadingSession(images_dir)


def reading_soon(cards, images_dir, network_dir):
    """Asks a helper that refused again after one second instead of twenty."""
    from src.services.scanner.core import readers
    readers.ASK_AGAIN = 1.
    return ReadingSession(images_dir)


def memory_breaks(cards, images_dir, network_dir):
    session = real(cards, images_dir, network_dir)

    def restore(items, rest):
        raise KeyError("another version")
    session.restore = restore
    return session


def limited(cards, images_dir, network_dir):
    """Answers with the limits it works with."""
    from src.services.scanner.core.session import ScanSession

    class Limited(CrashingSession):
        ENOUGH_PICTURES, SLOW, LIMITS = ScanSession.ENOUGH_PICTURES, ScanSession.SLOW, ScanSession.LIMITS
        check_limits, set_limits = ScanSession.check_limits, ScanSession.set_limits

        def add_frame(self, image, meta):
            return [Event("frame", meta.capture_id, item_id=f"{self.SLOW} {self.ENOUGH_PICTURES}")]
    return Limited()


MAC_HELPER = """
import json, os, sys, time
folder, simple = sys.argv[1], "fast" in sys.argv
with open(os.path.join(folder, "simple" if simple else "accurate"), "a") as file:
    file.write(f"{os.getpid()}\\n")
state = lambda name: os.path.exists(os.path.join(folder, name))
if simple and state("break fast"):
    sys.exit(1)
if not simple:
    with open(os.path.join(folder, "home"), "a") as file:
        file.write(os.environ.get("CFFIXED_USER_HOME", "-") + "\\n")
    prepared = os.path.join(os.environ.get("CFFIXED_USER_HOME", folder), "prepared for it")
    if not os.path.exists(prepared):                    # like macOS: kept, whether it is faulty or not
        with open(prepared, "w") as file:
            file.write("faulty" if state("faulty") else "sound")
    faulty = open(prepared).read() == "faulty"
drawn = [[text, 1.0, [0, 0, 9, 0, 9, 9, 0, 9], []] for text in json.loads(sys.argv[2])]
refused = not simple and state("refuse")            # as seen on a Mac: a helper refused once never recovers
for sent in sys.stdin:
    while state("hang") and not simple or state("hang all"):
        time.sleep(.02)
    if not simple and not refused and len(sent) > 20000:        # the drawn picture; the others here are small
        print(json.dumps(drawn[:-4] if faulty else drawn), flush=True)
        continue
    print("null" if refused else json.dumps([["SIMPLE" if simple else "ACCURATE", 1.0, [0, 0, 9, 0, 9, 9, 0, 9], []]]), flush=True)
"""


def mac_reader(folder):
    """The reader of a Mac with a helper of our own. Files in ``folder`` say how it behaves."""
    import sys

    from src.services.scanner.core.readers import AppleVisionReader, MacReader, _drawn
    script = os.path.join(folder, "helper.py")
    with open(script, "w") as file:
        file.write(MAC_HELPER)

    class Helper(AppleVisionReader):
        command = staticmethod(lambda _="": [sys.executable, script, folder, json.dumps(_drawn()[1])])
    home = os.path.join(folder, "own", "prepared")
    reader = MacReader(os.path.join(folder, "own"), best=Helper(first_timeout=8., timeout=1., home=home),
                       others=[Helper(first_timeout=8., timeout=1., simple=True)])
    reader.WAIT, reader.PAUSES, reader.LOOK_AGAIN = 1., (0., .3, .6), .1
    return reader


class MacSession(ReadingSession):
    def __init__(self, folder):
        CrashingSession.__init__(self)
        self.reader, self.forgotten = mac_reader(folder), []

    def match_crop(self, crop, card_id, owned, limit):
        self.reader.read(crop)
        found = SimpleNamespace(value=None, state="open", options=())
        return SimpleNamespace(set_code=found, first_edition=found, rarity=found, language=found), "Another Card", ()


def on_a_mac(cards, images_dir, network_dir):
    return MacSession(images_dir)


def mac_helpers(folder):
    """The command of every reader of macOS here is then the helper of our own."""
    import sys

    from src.services.scanner.core.readers import _drawn
    mac_reader(folder)
    return staticmethod(lambda _="": [sys.executable, os.path.join(folder, "helper.py"), folder, json.dumps(_drawn()[1])])


class ChoosingSession(MacSession):
    """With the real choice between readers. The answer to a picture is what was read."""

    def __init__(self, folder):
        from src.services.scanner.core import readers
        from src.services.scanner.core.session import ScanSession
        readers.AppleVisionReader.command = mac_helpers(folder)
        readers.DoctrReader.installed = staticmethod(lambda: False)
        readers.ChosenReader.PAUSE = .5
        super().__init__(folder)
        self.reader, self._reader_folder, self._upright = readers.create_reader(), "", ScanSession._upright
        self._use, self._each = ScanSession.use_reader, ScanSession.read_with_each

    def use_reader(self, name):
        return self._use(self, name)

    def read_with_each(self, image):
        return self._each(self, image)

    def add_frame(self, image, meta):
        return [Event("frame", meta.capture_id, item_id=self.reader.read(image)[0].text)]


def choosing(cards, images_dir, network_dir):
    return ChoosingSession(images_dir)


class SecondOpinion(CrashingSession):
    """The second reader needs three questions until it knows something, once."""
    left = 3

    @property
    def waiting(self):
        return self.left > 0

    def add_frame(self, image, meta):
        return [Event("frame", meta.capture_id)]

    def second_opinions(self):
        self.left -= 1
        return [] if self.left else [SimpleNamespace(id="item-1")]


class Asks(CrashingSession):
    """Every picture leaves a question, as long as somebody answers them; an answer settles its item."""

    def __init__(self):
        super().__init__()
        self.on, self.left = False, []

    def use_helper(self, on):
        self.on = on

    def add_frame(self, image, meta):
        self.left = [f"asks {meta.capture_id}"] if self.on else []
        return super().add_frame(image, meta)

    def take_questions(self):
        left, self.left = self.left, []
        return left

    def take_help(self, answer):
        return SimpleNamespace(id=answer) if answer else None


def asks(cards, images_dir, network_dir):
    return Asks()


def second_opinion(cards, images_dir, network_dir):
    return SecondOpinion()


def no_download(cards, images_dir, network_dir):
    """docTR's models cannot be downloaded at the first two tries."""
    from src.services.scanner.core.network import NetworkUnavailable
    from src.services.scanner.core.readers import DoctrReader
    tries = []

    def load():
        tries.append(1)
        if len(tries) < 3:
            raise NetworkUnavailable("download_failed")
        return lambda pictures: SimpleNamespace(pages=[SimpleNamespace(blocks=[])])

    class Session(CrashingSession):
        def add_frame(self, image, meta):
            try:
                self.reader.read(image)
            except OSError:
                return self.unread(meta)
            return [Event("frame", meta.capture_id)]
    session = Session()
    session.reader = DoctrReader(load)
    session.reader.RETRY = .1
    return session
