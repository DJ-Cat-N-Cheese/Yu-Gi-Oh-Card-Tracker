"""``/api/v1/updates``: status, switches, run now, what was collected."""

import os
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api import routes_updates
from src.api.auth import get_principal
from src.services import price_collection as pc
from src.services.price_collection import PriceArchive, PriceCollection
from src.services.sources import SourceClient, SourceStore
from src.services.update_scheduler import SCHEDULER_OFF_ENV, UpdateScheduler
from tests.test_price_collection import Site, guide
from tests.test_sources import settings


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.delenv(SCHEDULER_OFF_ENV, raising=False)
    store, chosen, archive = SourceStore(str(tmp_path / "s")), settings(), PriceArchive(str(tmp_path / "p"))
    scheduler = UpdateScheduler(PriceCollection(SourceClient(store, chosen, Site()), archive).jobs(), store, chosen)
    monkeypatch.setattr(routes_updates.updates, "update_scheduler", scheduler)
    monkeypatch.setattr(routes_updates.updates, "price_archive", archive)
    app = FastAPI()  # a plain FastAPI process, without the interface
    app.dependency_overrides[get_principal] = lambda: SimpleNamespace(scope="admin")
    app.include_router(routes_updates.router)
    client = TestClient(app)
    client.archive, client.scheduler = archive, scheduler
    return client


def test_status_and_switches(api):
    body = api.get("/api/v1/updates").json()
    assert body["enabled"] and [j["state"] for j in body["jobs"]] == ["due"] * 3
    assert [s["key"] for s in body["sources"]] == ["cardmarket", "tcgcsv", "ecb"]
    body = api.patch("/api/v1/updates", json={"sources": {"cardmarket": False}}).json()
    assert body["jobs"][0]["state"] == "off" and body["jobs"][1]["state"] == "due"
    assert api.post("/api/v1/updates/run", json={"jobs": ["prices_cardmarket"]}).status_code == 409
    assert api.patch("/api/v1/updates", json={"sources": {"nobody": True}}).status_code == 400
    assert api.patch("/api/v1/updates", json={"enabled": False}).json()["enabled"] is False
    assert api.post("/api/v1/updates/run", json={"jobs": ["nothing"]}).status_code == 404


def test_run_now_says_why_it_does_nothing(api, monkeypatch):
    monkeypatch.setenv(SCHEDULER_OFF_ENV, "off")
    answer = api.post("/api/v1/updates/run", json={})
    assert answer.status_code == 409 and "OPENYUGI_AUTO_UPDATES" in answer.json()["detail"]


def test_a_smaller_file_is_shown(api):
    api.scheduler.store.smaller("cardmarket", "cardmarket_guide", 30, 40, "2026-12-22")
    source = api.get("/api/v1/updates").json()["sources"][0]
    assert source["smaller"] == [{"name": "cardmarket_guide", "count": 30, "before": 40, "days": ["2026-12-22"]}]


def test_collected_days_and_rate(api):
    empty = api.get("/api/v1/updates/prices").json()
    assert empty["rate"] is None and empty["collected"][0]["days"] == 0
    for day in ("2026-12-20", "2026-12-22"):
        api.archive.store(pc.guide_document(guide(day), "2026-12-22T03:00:00Z"))
    body = api.get("/api/v1/updates/prices").json()["collected"][0]
    assert (body["first_day"], body["last_day"], body["missing_days"]) == ("2026-12-20", "2026-12-22", ["2026-12-21"])
    assert body["bytes"] > 0 and body["thinned_days"] == 0
    space = api.get("/api/v1/updates/prices").json()
    assert space["bytes_total"] >= body["bytes"] and space["thin_prices_after_days"] == 0
    assert api.patch("/api/v1/updates", json={"thin_prices_after_days": 30}).status_code == 400
    assert api.patch("/api/v1/updates", json={"thin_prices_after_days": 365}).status_code == 200
    assert api.get("/api/v1/updates/prices").json()["thin_prices_after_days"] == 365
    assert space["thinning"]["frees_bytes"] == 0 and "foil" in space["thinning"]["lost_for_good"]
    for day in ("2020-01-01", "2020-01-02"):
        api.archive.store(pc.guide_document(guide(day), "2026-12-22T03:00:00Z"))
    preview = api.get("/api/v1/updates/prices", params={"thin_after_days": 90}).json()["thinning"]
    size = os.path.getsize(api.archive.path("cardmarket", "2020-01-02"))
    assert (preview["after_days"], preview["files"], preview["frees_bytes"]) == (90, 1, size)
    assert api.get("/api/v1/updates/prices", params={"thin_after_days": 5}).status_code == 422
