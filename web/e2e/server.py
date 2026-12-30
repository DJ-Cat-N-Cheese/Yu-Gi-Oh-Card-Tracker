"""The server for the browser tests: real routes and pages, fictional data in a temporary folder, no internet.

Started by playwright.config.ts on WEB_TEST_PORT (8110) after ``vite build --mode e2e``.
"""

import os
import socket
import sys
import tempfile
from pathlib import Path

from fastapi.routing import APIRoute

WEB = Path(__file__).resolve().parent.parent
HOST, PORT = "127.0.0.1", int(os.environ.get("WEB_TEST_PORT") or 8110)


async def _offline() -> None:
    """Instead of the start step that would download the card catalog."""


def _stay_at_home() -> None:
    """As in tests/conftest.py: no address of the internet is looked up. Playtest had fetched the real card back."""
    look_up = socket.getaddrinfo

    def only_here(host, *args, **kwargs):
        name = host.decode() if isinstance(host, bytes) else host
        if name and name != "localhost" and not name.replace(".", "").isdigit() and ":" not in name:
            raise socket.gaierror(f"The test server asked for {name}. It has no internet: give it a stand-in.")
        return look_up(host, *args, **kwargs)

    socket.getaddrinfo = only_here


def _without_waiting_for_the_disk() -> None:
    """The data is thrown away, and no test cuts the power. Every save waits until the disk has it, one after the other;
    the shared machines on GitHub sometimes took seconds for that, and an Undo came after the test had given up."""
    from src.core import audit

    os.fsync = audit._durable_sync = lambda _file: None


def _picture_from_yugipedia(data: Path, card: int, file: str) -> None:
    """As after the search for pictures: the file name of the source says which printing the picture shows."""
    import json

    from demo import _picture

    _picture(data / "images" / f"{card}.jpg", card)
    (data / "image_sources.json").write_text(json.dumps({"images": {f"{card}.jpg": {
        "source": "yugipedia", "url": f"https://ms.yugipedia.com/a/b/{file}", "page": f"https://yugipedia.com/wiki/File:{file}", "sha256": "x"}}}))


def _keep_edits(file: str, quantity: int, interrupted: bool = False, condition: str = "", damaged: bool = False) -> str:
    """What the app leaves behind if it stops and cannot save: the first stack of ``file`` with another number."""
    from src.core.persistence import persistence
    from src.services import unsaved_edits

    edited = persistence.load_collection(file)
    entry = edited.cards[0].variants[0].entries[0]
    entry.quantity, entry.condition = quantity, condition or entry.condition
    name = unsaved_edits.keep(persistence, edited, file)
    if damaged:
        (Path(persistence.data_dir) / name).write_text("{")
    if interrupted:
        path = Path(persistence.data_dir) / name
        path.rename(path.with_name(name.replace(".unsaved", ".saving.unsaved")))
    return name


_holding: dict = {}


def _hold(file: str, seconds: float = 0) -> None:
    """Another program has this collection, until this is asked again without ``seconds``, at the latest after so many."""
    import subprocess

    if not seconds:
        _holding.pop(file).terminate()
        return
    code = ("import sys, time; from src.core.persistence import COLLECTIONS_DIR, exclusive_files\n"
            "with exclusive_files(f'{COLLECTIONS_DIR}/{sys.argv[1]}'): print('has it', flush=True); time.sleep(float(sys.argv[2]))")
    other = _holding[file] = subprocess.Popen([sys.executable, "-c", code, file, str(seconds)], stdout=subprocess.PIPE,
                                              env={**os.environ, "PYTHONPATH": str(WEB.parent)})
    other.stdout.readline()


def _old_storage(file: str, name: str) -> None:
    """A storage as an older version could name it, with the copies that have none yet."""
    from src.core.models import StorageDefinition
    from src.core.persistence import persistence

    collection = persistence.load_collection(file)
    collection.storage_definitions.append(StorageDefinition(name=name))
    for entry in (entry for card in collection.cards for variant in card.variants for entry in variant.entries):
        entry.storage_location = entry.storage_location or name
    persistence.save_collection(collection, file)


def _large(name: str) -> int:
    """A collection of 10,800 invented copies in five storages, for the speed test."""
    import json

    from src.core.models import Collection, CollectionCard, CollectionEntry, CollectionVariant, StorageDefinition
    from src.core.persistence import persistence

    storages = [f"Box {number}" for number in range(1, 6)]
    cards = [CollectionCard(card_id=card["id"], name=card["name"], variants=[CollectionVariant(
        variant_id=printing["variant_id"], set_code=printing["set_code"], rarity=printing["set_rarity"], image_id=card["id"],
        entries=[CollectionEntry(condition="Near Mint", language=language, quantity=3, storage_location=storages[(card["id"] + at) % 5])
                 for at, language in enumerate(("EN", "DE", "FR", "IT"))]) for printing in card["card_sets"]])
        for card in json.loads(Path("data/db/card_db.json").read_text(encoding="utf-8"))[:300]]
    persistence.save_collection(Collection(name=name, cards=cards, storage_definitions=[StorageDefinition(name=one) for one in storages]), f"{name}.json")
    return sum(entry.quantity for card in cards for variant in card.variants for entry in variant.entries)


def _ask(name: str, kinds: str, card: int = 1200) -> int:
    """Open questions about the card database, one for each of ``kinds``; ``name`` makes them the test's own."""
    from src.services.updates import catalog_updates as catalog
    from src.services.updates import tell_pages

    facts = {"printing": {"set_code": f"NEW-EN{card}", "set_name": "New Set", "rarity": "Rare", "image_id": card},
             "artwork": {"set_code": f"DS{card % 90 + 10}-EN900", "set_name": "Demo Set", "rarities": ["Rare"], "artworks": 3, "current_images": [1001], "image_ids": [1002, 1003]},
             "field": {"field": "desc", "current": f"Fictional text of card {card - 1000}.", "proposed": "A corrected text. " * 12},
             "many_changes": {"since": name, "field": "cards", "current": 14178, "proposed": 13002, "examples": [
                 {"card_id": 1002, "name": "Example Owl", "field": "level", "current": 4, "proposed": 7},
                 {"card_id": 1003, "name": "Example Bear", "field": "card_sets", "current": "DS12-EN003, Rare", "proposed": None}]},
             "unlisted": {"set_code": "DS10-EN902", "set_name": "Demo Set", "rarity": "Rare", "variant_id": "none"},
             "renumbered": {"field": "id", "current": card, "proposed": 9999}}
    asked = [{"id": f"{name}-{at}", "group": f"{name}-{at}", "kind": kind, "language": "en", "card_id": card + at, "name": f"{name} {at + 1}",
              "reason": "only one source says so", "seen": "2026-12-22", **facts[kind]} for at, kind in enumerate(kinds.split(","))]
    catalog.store.take_back([], asked)
    tell_pages()
    return len(asked)


def main() -> None:
    for name in [name for name in os.environ if name.startswith("OPENYUGI_")]:
        del os.environ[name]
    os.environ["OPENYUGI_AUTO_UPDATES"] = "off"  # nothing is fetched from the internet
    _stay_at_home()
    sys.path.insert(0, str(WEB.parent))
    _without_waiting_for_the_disk()
    with tempfile.TemporaryDirectory(prefix="openyugi-e2e-") as folder:
        os.chdir(folder)  # data/ and config.json are relative to the working directory
        from demo import write_demo_data

        write_demo_data(Path(folder) / "data", int(os.environ.get("DEMO_CARDS", "300")))
        _picture_from_yugipedia(Path(folder) / "data", 1290, "FictionalCard-DS10-EN-R-1E.png")
        if os.environ.get("DEMO_ART"):  # for the pictures in docs/
            from demo_art import draw_all

            draw_all(Path(folder) / "data", int(os.environ.get("DEMO_CARDS", "300")))
        from werkzeug.security import generate_password_hash

        from src.core.config import config_manager
        from src.services.api_key_service import FailedAttemptLimiter
        from src.services import playtest_duels
        from src.services.scanner.field_preview import preview
        from src.services.ygo_api import ygo_service
        from src.web import pages, sessions, shutdown
        from src.web.server import GracefulServer, server_config
        from src.web.app import create_app
        from money.scenes import install as install_money_scenes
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
        playtest_duels.PER_OWNER = playtest_duels.IN_ALL = 200  # all tests are one person
        shutdown.GRACE_SECONDS = 1.0
        app = create_app()
        app.router.routes.insert(0, APIRoute("/e2e/keep-edits", _keep_edits, methods=["POST"]))
        app.router.routes.insert(0, APIRoute("/e2e/hold", _hold, methods=["POST"]))
        app.router.routes.insert(0, APIRoute("/e2e/large", _large, methods=["POST"]))
        app.router.routes.insert(0, APIRoute("/e2e/ask", _ask, methods=["POST"]))
        app.router.routes.insert(0, APIRoute("/e2e/old-storage", _old_storage, methods=["POST"]))
        install_money_scenes(app)
        # The requests of the tests themselves use a connection again without looking whether the server closes it just then
        # (after 5 s), and fail with "socket hang up". What the page does when an answer is lost is tested in cards.spec.
        # asyncio: uvloop looks up names by itself and would go past _stay_at_home.
        config = server_config(app, host=HOST, port=PORT, log_level="warning", loop="asyncio", timeout_keep_alive=int(os.environ.get("KEEP_ALIVE", "300")))
        GracefulServer(config).run()
        os.chdir("/")


if __name__ == "__main__":
    main()
