"""Multi-user isolation: two accounts with deliberately different sentinel data; neither ever sees the other's.
Through the whole app with its middleware, on the real per-account folders (src/core/user_scope.py) in a temporary
working directory."""

import json
import os

import pytest

from src.api import common
from src.core import persistence as persistence_module
from src.core import user_scope
from tests.api_coverage_helpers import CARDS
from tests.web_helpers import WEB, server  # noqa: F401  (fixture)

SENTINEL_A, SENTINEL_B = "Sentinel Admin Vault", "Sentinel Alex Binder"


@pytest.fixture
def two(server, tmp_path, monkeypatch, request):  # noqa: F811
    monkeypatch.chdir(tmp_path)  # data/ of this test only
    user_scope.forget_instances()  # every per-account service begins anew in this directory
    request.addfinalizer(user_scope.forget_instances)
    monkeypatch.setattr(common, "persistence", persistence_module.persistence)

    async def catalog(language: str = "en"):
        return CARDS

    monkeypatch.setattr(common.ygo_service, "load_card_database", catalog)  # no internet in tests
    admin = server.browser()
    made = admin.post("/api/v1/users", json={"username": "alex", "password": "alex-password"}, headers=WEB).json()
    alex = server.browser(signed_in=False)
    assert alex.post("/api/v1/session", json={"username": "alex", "password": "alex-password"}, headers=WEB).status_code == 200
    return admin, alex, made["id"]


def test_collections_are_per_account(two, tmp_path):
    admin, alex, alex_id = two
    assert admin.post("/api/v1/collections", json={"name": SENTINEL_A}, headers=WEB).status_code == 201
    assert alex.post("/api/v1/collections", json={"name": SENTINEL_B}, headers=WEB).status_code == 201
    admin_list = json.dumps(admin.get("/api/v1/collections").json())
    alex_list = json.dumps(alex.get("/api/v1/collections").json())
    assert SENTINEL_A in admin_list and SENTINEL_B not in admin_list
    assert SENTINEL_B in alex_list and SENTINEL_A not in alex_list
    # Where the files are: the taken-over account keeps data/, the other its own folder.
    assert os.path.exists(tmp_path / "data" / "collections" / f"{SENTINEL_A}.json")
    assert os.path.exists(tmp_path / "data" / "users" / alex_id / "collections" / f"{SENTINEL_B}.json")
    # Asking by name for the other's collection finds nothing.
    for client, other in ((alex, SENTINEL_A), (admin, SENTINEL_B)):
        found, missing = client.get(f"/api/v1/collections/{other}.json"), client.get("/api/v1/collections/Never There.json")
        assert found.status_code == missing.status_code == 404
        assert found.json()["code"] == missing.json()["code"]  # the same answer as for a name that never existed
        assert found.json()["detail"].replace(other, "X") == missing.json()["detail"].replace("Never There", "X")


def test_the_same_name_in_two_accounts_are_two_collections(two):
    admin, alex, _ = two
    for client in (admin, alex):
        assert client.post("/api/v1/collections", json={"name": "Main"}, headers=WEB).status_code == 201
    assert alex.delete("/api/v1/collections/Main.json", headers=WEB).status_code == 200  # the own one
    assert alex.get("/api/v1/collections/Main.json").status_code == 404
    assert admin.get("/api/v1/collections/Main.json").status_code == 200  # never the other's


def test_decks_are_per_account(two, tmp_path):
    admin, alex, alex_id = two
    deck = {"main": [1001] * 40, "extra": [], "side": []}
    made = admin.post("/api/v1/decks", json={"name": SENTINEL_A, **deck}, headers=WEB)
    assert made.status_code in (200, 201), made.text
    assert alex.post("/api/v1/decks", json={"name": SENTINEL_B, **deck}, headers=WEB).status_code in (200, 201)
    assert SENTINEL_B not in json.dumps(admin.get("/api/v1/decks").json())
    assert SENTINEL_A not in json.dumps(alex.get("/api/v1/decks").json())
    assert os.path.exists(tmp_path / "data" / "users" / alex_id / "decks" / f"{SENTINEL_B}.ydk")
    assert alex.get(f"/api/v1/decks/{SENTINEL_A}.ydk").status_code == 404


def test_a_folder_is_named_by_an_account_id_only():
    for wrong in ("../etc", "alex", "A" * 32, "0" * 31, "../../" + "0" * 32):
        with pytest.raises(ValueError):
            user_scope.user_root(wrong)


def _buy(client, label):
    answer = client.post("/api/v1/ledger/transactions", headers=WEB, json={"type": "buy", "date": "2026-12-01", "lines": [
        {"item": {"kind": "card", "key": f"1/{label}", "label": label, "facets": {}}, "quantity": 1, "amount": "7.00"}]})
    assert answer.status_code == 201, answer.text
    return answer.json()["transaction"]["id"]


def test_the_ledger_is_per_account(two, tmp_path):
    admin, alex, alex_id = two
    mine, theirs = _buy(admin, SENTINEL_A), _buy(alex, SENTINEL_B)
    assert SENTINEL_B not in admin.get("/api/v1/ledger/transactions").text
    assert SENTINEL_A not in alex.get("/api/v1/ledger/transactions").text
    assert alex.get(f"/api/v1/ledger/transactions/{mine}").status_code == 404
    assert admin.get(f"/api/v1/ledger/transactions/{theirs}").status_code == 404
    assert alex.delete(f"/api/v1/ledger/transactions/{mine}", headers=WEB).status_code == 404
    assert admin.get(f"/api/v1/ledger/transactions/{mine}").status_code == 200  # untouched
    for client, other in ((admin, SENTINEL_B), (alex, SENTINEL_A)):
        for path in ("/api/v1/ledger/lots", "/api/v1/ledger/status", "/api/v1/ledger/balance", "/api/v1/ledger/operations", "/api/v1/purchases"):
            assert other not in client.get(path).text, path
    assert os.path.exists(tmp_path / "data" / "users" / alex_id / "ledger" / "journal.jsonl")


def _png() -> bytes:
    import io

    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (8, 8), (200, 30, 30)).save(out, "PNG")
    return out.getvalue()


PNG = _png()


def test_storages_their_pictures_and_preferences_are_per_account(two, tmp_path):
    admin, alex, alex_id = two
    assert admin.post("/api/v1/collections", json={"name": SENTINEL_A}, headers=WEB).status_code == 201
    made = admin.post(f"/api/v1/collections/{SENTINEL_A}.json/storage", json={"name": "Vault Box", "type": "Box"}, headers=WEB)
    assert made.status_code in (200, 201), made.text
    uploaded = admin.post(f"/api/v1/collections/{SENTINEL_A}.json/storage/Vault Box/image", files={"file": ("x.png", PNG, "image/png")}, headers=WEB)
    assert uploaded.status_code in (200, 201), uploaded.text
    picture = uploaded.json()["image_path"]
    assert admin.get(f"/media/storage/{picture}").status_code == 200
    assert alex.get(f"/media/storage/{picture}").status_code == 404  # not by guessing its name
    assert not os.path.exists(tmp_path / "data" / "users" / alex_id / "collections" / "storage" / picture)
    # Preferences: the collection last opened is the account's own choice.
    assert alex.post("/api/v1/collections", json={"name": SENTINEL_B}, headers=WEB).status_code == 201
    assert admin.patch("/api/v1/preferences", json={"collection": f"{SENTINEL_A}.json"}, headers=WEB).status_code == 200
    assert alex.patch("/api/v1/preferences", json={"collection": f"{SENTINEL_B}.json"}, headers=WEB).status_code == 200
    assert admin.get("/api/v1/preferences").json()["collection"] == f"{SENTINEL_A}.json"
    assert alex.get("/api/v1/preferences").json()["collection"] == f"{SENTINEL_B}.json"
    assert SENTINEL_A not in alex.get("/api/v1/preferences").text


def test_live_news_of_one_account_never_reaches_another(two, monkeypatch):
    from src.web import live

    channel = live.Channel(server_id="here", keep=50)
    monkeypatch.setattr(live, "channel", channel)
    channel.start()
    try:
        admin, alex, _ = two
        start = channel.position
        assert admin.post("/api/v1/collections", json={"name": SENTINEL_A}, headers=WEB).status_code == 201
        _buy(admin, SENTINEL_A)
        live.channel.publish("changes", "changed", {"areas": ["app"]}, owner=None)  # the server's own news

        def news(client):
            answer = client.get("/api/v1/live/poll", params={"after": start, "server_id": "here", "topics": ["collection", "changes", "jobs", "scan"]})
            assert answer.status_code == 200, answer.text
            return answer.json()["events"]

        mine, theirs = news(admin), news(alex)
        assert any(SENTINEL_A in json.dumps(event) for event in mine)
        assert not any(SENTINEL_A in json.dumps(event) for event in theirs)
        # Alex hears the server's news, and nothing of the other account.
        assert [(e["topic"], e["data"]) for e in theirs] == [("changes", {"areas": ["app"]})]
    finally:
        channel.stop()



