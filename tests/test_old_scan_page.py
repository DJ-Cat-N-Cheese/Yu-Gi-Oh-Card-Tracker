"""What waited on the scan and review pages of the version before the web app is there after the update.

``tests/old_scan_page`` was written by that version (969e30f7) with invented cards: three questions and one from an
import, one skipped, one discarded, and four scanned cards, one of them without a rarity.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
OLD = REPO / "tests" / "old_scan_page"

START = """
import json, os, sys
sys.path[:0] = [os.environ["REPO"], os.path.join(os.environ["REPO"], "web", "e2e")]
from fastapi.testclient import TestClient
from src.services.ygo_api import ygo_service
ygo_service.start_overlay_migration = lambda: None
from src.web.app import create_app

with TestClient(create_app(), headers={"X-OpenYuGi-Client": "web"}) as client:
    def send(method, path, **options):
        answer = client.request(method, "/api/v1" + path, **options)
        assert answer.status_code < 300, (method, path, answer.status_code, answer.text)
        return answer
    send("POST", "/session", json={"username": "admin", "password": "admin"})
    def seen():
        return {"scans": send("GET", "/scan/items", params={"state": "ready"}).json(), "open": send("GET", "/review/items").json(),
                "skipped": send("GET", "/review/items", params={"state": "skipped"}).json()}
    result = {"before": seen()}
    pictures = {item["id"]: client.get(f"/api/v1/review/items/{item['id']}/frame") for item in result["before"]["open"]["items"]}
    result["pictures"] = [name for name, answer in pictures.items() if answer.status_code == 200 and answer.content == open(os.environ["PICTURE"], "rb").read()]
    if os.environ.get("ANSWER"):
        chosen = json.loads(os.environ["ANSWER"])
        result["refused"] = client.post(f"/api/v1/review/items/{chosen['id']}/resolve", json={**chosen["answer"], "rarity": None}).status_code
        result["answered"] = send("POST", f"/review/items/{chosen['id']}/resolve", json=chosen["answer"]).json()["items"][0]
        result["after"] = seen()
    print(json.dumps(result))
"""


def start(home, answer=None):
    clean = {name: value for name, value in os.environ.items() if not name.startswith("OPENYUGI_") and name != "PYTHONPATH"}
    done = subprocess.run([sys.executable, "-c", START], cwd=home, capture_output=True, text=True, timeout=120,
                          env={**clean, "OPENYUGI_AUTO_UPDATES": "off", "REPO": str(REPO), "PICTURE": str(next(OLD.glob("*.jpg"))),
                               "ANSWER": json.dumps(answer) if answer else ""})
    assert done.returncode == 0, done.stderr[-3000:]
    return json.loads(done.stdout.splitlines()[-1])


def cards(page):
    return sorted((item["name"], item["set_code"], item["rarity"]) for item in page["items"])


def test_cards_and_questions_of_the_old_pages_are_there_once(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(REPO / "web" / "e2e"))
    from demo import write_demo_data

    data = tmp_path / "data"
    write_demo_data(data, 30)
    (data / "scans").mkdir()
    shutil.copy(OLD / "scans_temp.json", data / "scans")
    shutil.copy(OLD / "review_queue.json", data)
    frames = data / "review_queue.json.frames"
    frames.mkdir(mode=0o700)
    for picture in OLD.glob("*.jpg"):
        shutil.copy(picture, frames)
        (frames / picture.name).chmod(0o600)

    first = start(tmp_path)["before"]
    assert cards(first["scans"]) == [("Iron Dragon 10", "DS20-EN010", "Secret Rare")] * 2 + [("Lunar Dragon 11", "DS21-EN011", "Starlight Rare")]
    questions = {item["name"]: item for item in first["open"]["items"]}
    assert len(questions) == first["open"]["total"] == 6, list(questions)
    assert "Frozen Dragon 6" in questions and not first["skipped"]["items"]  # skipped there: it waits like the others
    assert "Gilded Dragon 7" not in questions  # discarded there

    # A question about a row whose rarity was no rarity, and a scanned card without one: both are asked, nothing is guessed.
    # The first has nothing to choose from the old list; any printing of the card can be said.
    assert questions["Hollow Dragon 4"]["rarity"] is None and questions["Azure Knight 12"]["rarity"] in (None, "Unknown")
    waiting = questions["Hollow Dragon 4"]
    answer = {"card_id": 1004, "set_code": "DS14-EN004", "rarity": "Secret Rare", "language": "EN", "first_edition": False,
              "revision": waiting["revision"]}
    second = start(tmp_path, {"id": waiting["id"], "answer": answer})
    assert second["before"] == first  # a second start takes nothing over again
    assert len(second["pictures"]) == 1
    assert second["refused"] == 422
    assert (second["answered"]["rarity"], second["answered"]["set_code"]) == ("Secret Rare", "DS14-EN004")
    assert second["after"]["open"]["total"] == 5 and len(second["after"]["scans"]["items"]) == 4

    for name, place in (("review_queue.json", data), ("scans_temp.json", data / "scans")):
        assert (place / name).read_bytes() == (OLD / name).read_bytes()  # for the way back
