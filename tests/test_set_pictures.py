"""Set pictures as jobs: polite, stoppable, resumable, and a picture that is there is never lost. And the sample collection."""

import io
import json
import time
from types import SimpleNamespace

import pytest
from PIL import Image

from src.core import persistence as persistence_module
from src.core.audit import audit
from src.core.models import ApiCard
from src.core.persistence import PersistenceManager
from src.services import sample_generator, set_pictures, sources
from src.services.image_manager import image_manager
from src.services.jobs import JobKind, JobService
from src.services.ygo_api import ygo_service
from tests.web_helpers import WEB, server  # noqa: F401  (fixture)

SETS = [{"id": code, "code": code, "name": name, "primary": True, "image": f"https://images.ygoprodeck.com/images/sets/{code}.jpg"}
        for code, name in (("AAA", "First Set"), ("BBB", "Second Set"), ("CCC", "Third | Set"))]


def picture(shade=0, height=300):
    out = io.BytesIO()
    Image.new("RGB", (200, height), (shade, 0, 0)).save(out, "PNG")
    return out.getvalue()


def answer(content=b"", status=200, doc=None):
    return SimpleNamespace(status_code=status, content=content, json=lambda: doc)


@pytest.fixture
def world(tmp_path, monkeypatch):
    audit.set_directory(str(tmp_path / "audit"))
    monkeypatch.setattr(persistence_module, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(sources, "SOURCES_DIR", str(tmp_path / "sources"))
    monkeypatch.setattr(image_manager, "sets_dir", str(tmp_path / "sets"))
    world = SimpleNamespace(asked=[], answers={}, stored=[], tmp=tmp_path)

    def fetch(url, params=None, timeout=0):
        world.asked.append((url, params))
        found = world.answers.get(url, answer(picture()))
        if isinstance(found, BaseException):
            raise found
        return found(params) if callable(found) else found

    async def sets():
        return SETS

    async def store(rows):
        world.stored.append(rows)

    monkeypatch.setattr(set_pictures.sources, "fetch", fetch)
    monkeypatch.setattr(ygo_service, "get_all_sets_info", sets)
    monkeypatch.setattr(ygo_service, "store_set_list", store)
    world.answers[set_pictures.SETS_API_URL] = answer(doc=[{"set_name": "First Set"}])
    services = []

    def run(handler, wait=True, resume=False):
        service = JobService()
        services.append(service)
        service.register(JobKind("pictures", "Pictures", handler))
        service.start()
        if not resume:
            service.run_now("pictures")
        until(lambda: not wait or service.list()[0].state in ("done", "failed", "cancelled"))
        if not wait:
            return service
        service.stop()  # it has saved the end of the run; the next service reads it
        return service.list()[0]

    world.run = run
    yield world
    for service in services:
        service.stop()
    audit.set_directory(None)


def until(met, seconds=10):
    end = time.monotonic() + seconds
    while not met():
        assert time.monotonic() < end, "It did not happen"
        time.sleep(0.01)


def file_of(code):
    return open(image_manager.get_set_image_path(code), "rb").read()


def test_the_list_and_only_what_is_missing(world):
    (world.tmp / "sets").mkdir()
    (world.tmp / "sets" / "AAA.jpg").write_bytes(picture(9))
    world.answers[SETS[1]["image"]] = answer(picture(height=100))  # too small to be worth it
    run = world.run(set_pictures._from_ygoprodeck)
    assert (run.state, run.done, run.total, dict(run.counts)) == ("done", 3, 3, {"there": 1, "without": 1, "loaded": 1}), run.error
    assert file_of("AAA") == picture(9) and file_of("CCC") == picture() and world.stored
    [entry] = audit.query(entity_type="images")["items"]
    assert entry["summary"] == "Loaded 1 set pictures from YGOPRODeck"


def yugipedia(shade):
    def pages(params):
        titles = params["titles"].split("|")
        assert titles == ["First Set", "Second Set", "Third   Set"]
        return answer(doc={"query": {
            "normalized": [{"from": "Third   Set", "to": "Third Set"}], "redirects": [{"from": "First Set", "to": "First Set (TCG)"}],
            "pages": [{"title": "First Set (TCG)", "thumbnail": {"source": f"https://ms.yugipedia.com/{shade}-a.png"}},
                      {"title": "Second Set", "missing": True}, {"title": "Third Set", "thumbnail": {"source": f"https://ms.yugipedia.com/{shade}-c.png"}}]}})
    return pages


def test_yugipedia_takes_the_place_of_the_others_and_only_loads_new_ones_later(world):
    (world.tmp / "sets").mkdir()
    for code in ("AAA", "BBB", "CCC"):
        (world.tmp / "sets" / f"{code}.jpg").write_bytes(picture(9))
    world.answers[set_pictures.YUGIPEDIA_API] = yugipedia(1)
    world.answers["https://ms.yugipedia.com/1-a.png"] = answer(picture(50))
    world.answers["https://ms.yugipedia.com/1-c.png"] = answer(b"<html>not a picture")
    run = world.run(set_pictures._from_yugipedia)
    assert (run.state, dict(run.counts)) == ("done", {"loaded": 1, "without": 2}), run.error
    assert file_of("AAA") == picture(50) and file_of("BBB") == file_of("CCC") == picture(9)  # nothing is lost
    world.asked.clear()
    assert dict(world.run(set_pictures._from_yugipedia).counts) == {"there": 1, "without": 2}
    assert [url for url, _ in world.asked] == [set_pictures.YUGIPEDIA_API, "https://ms.yugipedia.com/1-c.png"]


@pytest.mark.parametrize("refusal", [answer(status=403), answer(status=503), sources.SourceError("ygoprodeck", "waiting")])
def test_a_source_that_refuses_ends_the_run(world, refusal):
    world.answers[SETS[1]["image"]] = refusal
    run = world.run(set_pictures._from_ygoprodeck)
    assert run.state == "failed" and "ygoprodeck" in run.error.lower()
    assert [url for url, _ in world.asked][-1] == SETS[1]["image"]


def test_an_interrupted_run_goes_on_and_a_stopped_one_does_not(world):
    slow = {"on": True}

    def slowly(_params):
        while slow["on"]:
            time.sleep(0.01)
        return answer(picture())

    world.answers[SETS[1]["image"]] = slowly
    service = world.run(set_pictures._from_ygoprodeck, wait=False)
    until(lambda: any(url == SETS[1]["image"] for url, _ in world.asked))
    file = world.tmp / "jobs" / "pictures.json"
    killed = {**json.loads(file.read_text()), "position": "AAA", "state": "running"}  # what the last save may hold
    service.cancel(service.list()[0].id)
    slow["on"] = False
    until(lambda: service.list()[0].state == "cancelled")
    assert not any(url == SETS[2]["image"] for url, _ in world.asked)

    service.stop()
    world.answers[SETS[1]["image"]] = answer(picture())
    file.write_text(json.dumps(killed))
    world.asked.clear()
    world.run(set_pictures._from_ygoprodeck, resume=True)
    assert [url for url, _ in world.asked] == [SETS[2]["image"]]  # not the list, not the ones before


def test_a_picture_from_an_unknown_site_is_not_asked_for(world, monkeypatch):
    monkeypatch.setitem(SETS[0], "image", "http://192.168.1.1/a.jpg")
    assert world.run(set_pictures._from_ygoprodeck).state == "done"
    assert "http://192.168.1.1/a.jpg" not in [url for url, _ in world.asked]


def test_only_an_admin_starts_it(server, monkeypatch):  # noqa: F811
    started = []
    monkeypatch.setattr("src.api.routes_images.jobs", SimpleNamespace(
        run_now=lambda kind: started.append(kind) or SimpleNamespace(public=lambda: {
            "id": "1", "kind": kind, "title": "x", "state": "waiting", "done": 0, "total": None, "counts": {}, "can_cancel": True})))
    client = server.browser(signed_in=False)
    for scope in ("read", "write"):
        assert client.post("/api/v1/images/sets", json={"source": "yugipedia"}, headers=server.bearer(scope)).status_code == 403
    admin = server.bearer("admin")
    assert client.post("/api/v1/images/sets", json={"source": "elsewhere"}, headers=admin).status_code == 422
    assert client.post("/api/v1/images/sets", json={"source": "yugipedia"}, headers=admin).status_code == 202
    assert started == ["set_pictures_yugipedia"]


def test_a_sample_collection_never_takes_the_place_of_another(server, tmp_path, monkeypatch):  # noqa: F811
    store = PersistenceManager(data_dir=str(tmp_path / "collections"), decks_dir=str(tmp_path / "decks"))
    monkeypatch.setattr(sample_generator, "persistence", store)
    cards = [ApiCard(id=n, name=f"Demo {n}", type="Normal Monster", frameType="normal", desc="",
                     card_sets=[{"set_name": "Demo", "set_code": f"DEM-EN{n:03d}", "set_rarity": "Rare", "set_price": "1"}],
                     card_images=[{"id": n, "image_url": "", "image_url_small": ""}]) for n in range(1, 130)]

    async def load(*_args):
        return cards

    async def nothing(*_args):
        return []

    monkeypatch.setattr(ygo_service, "load_card_database", load)
    client = server.browser()
    assert client.post("/api/v1/collections/sample", headers=server.bearer("read")).status_code in (401, 403)
    files = [client.post("/api/v1/collections/sample", headers=WEB).json()["file"] for _ in range(3)]
    assert files == ["Sample Collection.json", "Sample Collection (1).json", "Sample Collection (2).json"]
    made = store.load_collection(files[1])
    assert len(made.cards) == 100
    assert made.name == "Sample Collection (1)"
    monkeypatch.setattr(ygo_service, "load_card_database", nothing)
    monkeypatch.setattr(ygo_service, "fetch_card_database", nothing)
    assert client.post("/api/v1/collections/sample", headers=WEB).json()["code"] == "no_card_database"


# Their rights are tested above.
SAMPLE_AND_SET_PICTURES = {("POST", "/api/v1/images/sets"), ("POST", "/api/v1/collections/sample")}
