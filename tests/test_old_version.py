"""There is a way back: the version before the web app reads and changes what this version has written.

The old code comes from the git history (``tests/old_version.txt``); without it the test is skipped, except on CI,
which fetches it (``OPENYUGI_REQUIRE_OLD_VERSION``).
"""

import io
import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
OLD_COMMIT = (REPO / "tests" / "old_version.txt").read_text().strip()

WRITE_WITH_THE_NEW_VERSION = """
import os, sys
sys.path[:0] = [os.environ["REPO"], os.path.join(os.environ["REPO"], "web", "e2e")]
from demo import write_demo_data
from pathlib import Path
write_demo_data(Path("data"), 60)
from fastapi.testclient import TestClient
from src.services.ygo_api import ygo_service
ygo_service.start_overlay_migration = lambda: None
from src.web.app import create_app

with TestClient(create_app(), headers={"X-OpenYuGi-Client": "web"}) as client:
    def send(method, path, **options):
        answer = client.request(method, "/api/v1" + path, **options)
        assert answer.status_code < 300, (method, path, answer.status_code, answer.text)
        return answer.json()

    send("POST", "/session", json={"username": "admin", "password": "admin"})
    send("POST", "/collections", json={"name": "Way back"})
    send("POST", "/collections/Way back.json/storage", json={"name": "Box", "type": "Box"})
    card = {"card_id": 1024, "set_code": "DS18-EN024", "rarity": "Common"}
    send("POST", "/collections/Way back.json/cards", params={"response": "summary"}, json={**card, "quantity": 3})
    added = send("POST", "/collections/Way back.json/cards", params={"response": "summary"}, json={**card, "quantity": 5, "language": "DE"})
    send("POST", "/undo", json={"operation_id": added["undo_id"]})
    send("POST", "/collections/Way back.json/entries/move", params={"response": "summary"},
         json={"entry": card, "to_storage": "Box", "quantity": 1})
    send("POST", "/decks", json={"name": "Way back", "main": [1024, 1024]})
    send("PATCH", "/decks/Way back.ydk/metadata", json={"notes": "From the new version"})
assert len([name for name in os.listdir("data/backups") if name.endswith(".zip")]) == 1
"""

CHANGE_WITH_THE_OLD_VERSION = """
import json, os, sys
sys.path.insert(0, os.environ["OLD"])
from src.core.persistence import persistence
import src.core.persistence as module
assert os.path.realpath(module.__file__).startswith(os.path.realpath(os.environ["OLD"]))
from src.core.audit import audit
from src.core.changelog_manager import changelog_manager
from src.services.backup_service import export_bundle, verify_bundle
from src.services.deck_library import deck_library_service
from src.services.undo_service import UndoService

def stacks(name):
    return sorted([entry.quantity, entry.storage_location, entry.language] for card in persistence.load_collection(name).cards
                  for variant in card.variants for entry in variant.entries)

persistence.load_ui_state()
names = persistence.list_collections()
seen = {"collections": {name: len(persistence.load_collection(name).cards) for name in names}, "stacks": stacks("Way back.json"),
        "changes": len(changelog_manager.load_history("Way back.json")), "deck": persistence.load_deck("Way back.ydk").main,
        "notes": next(deck.notes for deck in deck_library_service.list_deck_entries() if deck.filename == "Way back.ydk")}
UndoService.undo_last(persistence, changelog_manager, "Way back.json")
seen["after_undo"] = stacks("Way back.json")
import shutil
shutil.copytree("data", "../further/data")
back = os.getcwd()
os.chdir("../further")
undone = [UndoService.undo_last(persistence, changelog_manager, "Way back.json") for _ in range(2)]
seen["further"] = [[bool(one) for one in undone], stacks("Way back.json"), [one.name for one in persistence.load_collection("Way back.json").storage_definitions]]
os.chdir(back)
collection = persistence.load_collection("Way back.json")
collection.cards[0].variants[0].entries[0].quantity = 9
persistence.save_collection(collection, "Way back.json")
export_bundle("old.zip", "data", include_images=False, check_overlay=False)
verify_bundle("old.zip")
print(json.dumps(seen))
"""

READ_WITH_THE_NEW_VERSION = """
import json, os, sys
sys.path.insert(0, os.environ["REPO"])
from src.core.persistence import persistence
print(json.dumps([entry.quantity for card in persistence.load_collection("Way back.json").cards
                  for variant in card.variants for entry in variant.entries]))
"""


def _run(code, folder, **places):
    clean = {name: value for name, value in os.environ.items() if not name.startswith("OPENYUGI_") and name != "PYTHONPATH"}
    done = subprocess.run([sys.executable, "-c", code], cwd=folder, capture_output=True, text=True, timeout=120,
                          env={**clean, "OPENYUGI_AUTO_UPDATES": "off", **places})
    assert done.returncode == 0, done.stderr[-3000:]
    results = [line for line in done.stdout.splitlines() if line.startswith(("{", "["))]  # a slow backup says in words that it is finished
    return json.loads(results[-1]) if results else None


def test_the_version_before_reads_and_changes_the_data(tmp_path):
    archive = subprocess.run(["git", "archive", OLD_COMMIT, "src"], cwd=REPO, capture_output=True, check=False)
    if archive.returncode:
        assert not os.environ.get("OPENYUGI_REQUIRE_OLD_VERSION"), archive.stderr.decode()
        pytest.skip("the old version is not in this copy of the repository")
    old, home = tmp_path / "old", tmp_path / "home"
    home.mkdir()
    with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as files:
        files.extractall(old, filter="data")

    _run(WRITE_WITH_THE_NEW_VERSION, home, REPO=str(REPO))
    seen = _run(CHANGE_WITH_THE_OLD_VERSION, home, OLD=str(old))
    assert seen["collections"]["Way back.json"] == 1 and len(seen["collections"]) > 1
    assert seen["stacks"] == [[1, "Box", "EN"], [2, None, "EN"]]
    assert seen["changes"] == 3  # the storage, the copies and the move; what was taken back does not count
    assert (seen["deck"], seen["notes"]) == ([1024, 1024], "From the new version")
    assert seen["after_undo"] == [[3, None, "EN"]]  # the move, which the new version had made
    # The old version cannot take back a new storage. It must not fail or lose anything over it.
    assert seen["further"] == [[True, True], [], ["Box"]]
    assert _run(READ_WITH_THE_NEW_VERSION, home, REPO=str(REPO)) == [9]


READ_PRICES = """
import json, os, sys
sys.path.insert(0, os.environ["CODE"])
import src.services.market_values as module
assert os.path.realpath(module.__file__).startswith(os.path.realpath(os.environ["CODE"]))
from src.core.models import ApiCard
from src.services.price_collection import PriceArchive
from src.services.price_history import PriceHistoryStore
from src.services.sources import SourceStore

book = module.PriceBook(PriceArchive("prices"), SourceStore("sources"), lambda: PriceHistoryStore("h.json", "a.json", "b.json"))
refs = [module.CardRef(3, "PLN-EN003", "Ultra Rare"), module.CardRef(3, "MIX-EN003", "Secret Rare")]
def seen():
    found = [book.products(ref) for ref in refs]
    return [one and [list(one.link.products), one.link.method] for one in found]
before = seen()
if os.environ["BUILD"]:
    book.build([ApiCard(**card) for card in json.load(open("cards.json"))], "x")
print(json.dumps({"before": before, "after": seen(), "files": sorted(name for name in os.listdir("prices") if "links" in name)}))
"""


def test_the_version_before_reads_prices_and_links_of_this_one(tmp_path):
    """``version_before.txt``: the last one without a file of its own for the links by rarity."""
    commit = (REPO / "tests" / "version_before.txt").read_text().strip()
    archive = subprocess.run(["git", "archive", commit, "src"], cwd=REPO, capture_output=True, check=False)
    if archive.returncode:
        assert not os.environ.get("OPENYUGI_REQUIRE_OLD_VERSION"), archive.stderr.decode()
        pytest.skip("the version before is not in this copy of the repository")
    old, home = tmp_path / "old", tmp_path / "home"
    with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as files:
        files.extractall(old, filter="data")

    from src.services.price_collection import PriceArchive
    from src.services.sources import SourceStore, write_json
    from tests.test_market_values import CARDS, DAY, catalog, prices
    from tests.test_price_series import cardmarket

    archive_, store = PriceArchive(str(home / "prices")), SourceStore(str(home / "sources"))
    store.write("cardmarket_singles", json.dumps({"products": [
        {"idProduct": base + n, "idExpansion": e, "name": f"Test Card {chr(65 + n)}"}
        for base, e in ((1000, 1), (2000, 2), (3000, 2)) for n in range(1, CARDS + 1)]}).encode())
    store.write("cardmarket_sealed", json.dumps({"products": [
        {"idProduct": 9000 + e, "idExpansion": e, "name": f"{name} Set Booster Box", "categoryName": "Display"}
        for e, name in ((1, "Plain"), (2, "Mixed"))]}).encode())
    archive_.store(cardmarket(DAY, prices()))
    (home / "cards.json").write_text(json.dumps([card.model_dump(mode="json", by_alias=True) for card in catalog()]))
    link = {"item": "card:3/secret3", "cardmarket": 3003, "source": "manual", "recorded_at": "2026-12-10T10:00:00Z", "moved": True}
    key = "card:3|MIX-EN003|secretrare|"
    write_json(str(home / "prices" / "recorded_links.json"), {"schema_version": 1, "links": {key: link}, "before": {key: [link]}})

    new = _run(READ_PRICES, home, CODE=str(REPO), BUILD="yes")
    assert new["after"] == [[[1003], "exact"], [[3003], "recorded"]] and new["files"] == ["product_links.json.gz", "recorded_links.json"]
    # It does not even see the new file, so nothing fails until it has built its own.
    back = _run(READ_PRICES, home, CODE=str(old), BUILD="")
    assert back["before"] == [None, [[3003], "recorded"]]
    back = _run(READ_PRICES, home, CODE=str(old), BUILD="yes")
    assert back["after"] == new["after"] and back["files"] == ["links.json.gz", *new["files"]]
    assert _run(READ_PRICES, home, CODE=str(REPO), BUILD="")["before"] == new["after"]
