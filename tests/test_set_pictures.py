"""Set pictures as jobs: polite, stoppable, resumable, and a picture that is there is never lost. And the sample collection."""

import asyncio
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
from src.services import catalog_sets, sample_generator, set_picture_files, set_pictures, sources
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


def loaded(shade=0):
    return set_pictures._scaled(picture(shade))


def answer(content=b"", status=200, doc=None):
    return SimpleNamespace(status_code=status, content=content, json=lambda: doc)


@pytest.fixture
def world(tmp_path, monkeypatch):
    audit.set_directory(str(tmp_path / "audit"))
    monkeypatch.setattr(persistence_module, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(sources, "SOURCES_DIR", str(tmp_path / "sources"))
    monkeypatch.setattr(image_manager, "sets_dir", str(tmp_path / "sets"))
    world = SimpleNamespace(asked=[], answers={}, stored=[], early=[], tmp=tmp_path)

    def fetch(url, params=None, timeout=0, most=None, early=False):
        world.asked.append((url, params))
        world.early.append(early)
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
    return open(set_pictures.loaded_path(next(one for one in SETS if one["code"] == code)), "rb").read()


def test_the_list_and_only_what_is_missing(world):
    (world.tmp / "sets").mkdir()
    (world.tmp / "sets" / "AAA.jpg").write_bytes(picture(9))
    world.answers[SETS[1]["image"]] = answer(picture(height=100))  # too small to be worth it
    run = world.run(set_pictures._from_ygoprodeck)
    assert (run.state, run.done, run.total, dict(run.counts)) == ("done", 3, 3, {"there": 1, "without": 1, "loaded": 1}), run.error
    assert file_of("AAA") == picture(9) and file_of("CCC") == loaded() and world.stored
    [entry] = audit.query(entity_type="images")["items"]
    assert entry["summary"] == "Loaded 1 set pictures from YGOPRODeck"


def yugipedia(shade):
    def pages(params):
        titles = params["titles"].split("|")
        assert titles == ["First Set", "Second Set", "Third   Set"]
        return answer(doc={"query": {
            "normalized": [{"from": "Third   Set", "to": "Third Set"}], "redirects": [{"from": "First Set", "to": "First Set (TCG)"}],
            "pages": [{"title": "First Set (TCG)", "original": {"source": f"https://img.yugipedia.com/{shade}-a.png"}},
                      {"title": "Second Set", "missing": True}, {"title": "Third Set", "original": {"source": f"https://img.yugipedia.com/{shade}-c.png"}}]}})
    return pages


def test_yugipedia_takes_the_place_of_the_others_and_only_loads_new_ones_later(world):
    (world.tmp / "sets").mkdir()
    for code in ("AAA", "BBB", "CCC"):
        (world.tmp / "sets" / f"{code}.jpg").write_bytes(picture(9))
    world.answers[set_pictures.YUGIPEDIA_API] = yugipedia(1)
    world.answers["https://img.yugipedia.com/1-a.png"] = answer(picture(50))
    world.answers["https://img.yugipedia.com/1-c.png"] = answer(b"<html>not a picture")
    run = world.run(set_pictures._from_yugipedia)
    assert (run.state, dict(run.counts)) == ("done", {"loaded": 1, "without": 2}), run.error
    assert file_of("AAA") == loaded(50) and file_of("BBB") == file_of("CCC") == picture(9)  # nothing is lost
    world.asked.clear()
    assert dict(world.run(set_pictures._from_yugipedia).counts) == {"there": 1, "without": 2}
    assert [url for url, _ in world.asked] == [set_pictures.YUGIPEDIA_API, "https://img.yugipedia.com/1-c.png"]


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


@pytest.mark.parametrize("handler", [set_pictures._from_ygoprodeck, set_pictures._from_yugipedia])
def test_only_a_run_that_a_person_starts_asks_a_source_that_refused_before_its_time(world, handler):
    world.answers[set_pictures.YUGIPEDIA_API] = world.answers[set_pictures.SETS_API_URL] = answer(status=503)
    run = world.run(handler)
    assert run.state == "failed" and world.early == [True]
    (world.tmp / "jobs" / "pictures.json").write_text(json.dumps({**run.saved(), "state": "running"}))  # the app ended before the run did
    world.early.clear()
    assert world.run(handler, resume=True).state == "failed" and world.early == [False]


ALPHA = {"id": "ALP~alpha", "code": "ALP", "name": "Alpha", "primary": True, "image": "https://images.ygoprodeck.com/images/sets/ALP.jpg"}
SPECIAL = {**ALPHA, "id": "ALP~alpha-special-edition", "name": "Alpha: Special Edition", "primary": False}
OTHER = {**ALPHA, "id": "ALP~magazine-prize", "name": "Magazine prize", "primary": False}
SHARING = {one["id"]: one for one in (ALPHA, SPECIAL, OTHER)}


@pytest.fixture
def shared(world, monkeypatch):
    """Three sets with one code. ``shown(ref)`` is the picture that ``/media/sets`` answers with."""
    async def info(ref):
        return ALPHA if ref == "ALP" else SHARING.get(ref)

    async def sets():
        return list(SHARING.values())

    async def once(key, download):
        world.asked.append((key, None))
        return await download()

    async def ensure(key, _url):
        set_pictures._save(ALPHA, picture(1))
        return image_manager.get_set_image_path(key)

    monkeypatch.setattr(ygo_service, "get_set_info", info)
    monkeypatch.setattr(ygo_service, "get_all_sets_info", sets)
    monkeypatch.setattr(image_manager, "ensure_set_image", ensure)
    (world.tmp / "sets").mkdir()

    def shown(ref):
        path = asyncio.run(set_pictures.shown_path(ref, once))
        return path and open(path, "rb").read()

    return shown


def adopt(world, sets=None):
    set_picture_files.name_by_id(sets or SHARING.values(), str(world.tmp))


def test_a_set_never_shows_the_picture_of_another_one_with_its_code(world, shared):
    (world.tmp / "sets" / "ALP.jpg").write_bytes(picture(9))  # from an earlier version
    adopt(world)
    assert shared("ALP") == shared("ALP~alpha") == picture(9)  # used again, not fetched again
    assert shared("ALP~alpha-special-edition") == picture(9)  # a part of it
    assert shared("ALP~magazine-prize") is None and world.asked == []


def files(world):
    return {file.name: file.read_bytes() for file in (world.tmp / "sets").iterdir()}


def test_the_picture_of_a_code_stays_with_its_set_when_another_one_becomes_the_main_set(world, shared):
    (world.tmp / "sets" / "ALP.jpg").write_bytes(picture(9))
    sources.write_json(set_pictures._known_path(), {"ALP": "https://img.yugipedia.com/a.png", "X": "x"})
    adopt(world)
    after = [{**ALPHA, "primary": False}, {**OTHER, "primary": True}]
    for _ in range(2):  # also when it runs again
        adopt(world, after)
    assert set_pictures.loaded_path(after[1]) is None
    assert open(set_pictures.loaded_path(after[0]), "rb").read() == picture(9)
    assert set_pictures._known()[ALPHA["id"]] == set_pictures._known()["ALP"] and set_pictures._known()["X"] == "x"


def test_new_names_for_pictures_can_be_interrupted_and_delete_nothing(world, shared, monkeypatch):
    beta = {**ALPHA, "id": "BET~beta", "code": "BET", "name": "Beta"}
    old = {"ALP.jpg": picture(1), "BET.jpg": picture(2), "BETbeta.jpg": picture(3), "UNKNOWN.jpg": picture(4)}
    for name, content in old.items():
        (world.tmp / "sets" / name).write_bytes(content)
    with monkeypatch.context() as broken:
        broken.setattr(set_picture_files.os, "replace", lambda *_args: (_ for _ in ()).throw(OSError("disk")))
        adopt(world, [ALPHA, beta])
    assert files(world) == old
    for _ in range(2):
        adopt(world, [ALPHA, beta])
        assert files(world) == {"ALPalpha.jpg": picture(1), "BET.jpg.earlier": picture(2), "BETbeta.jpg": picture(3), "UNKNOWN.jpg": picture(4)}


def test_an_address_stays_with_the_picture_that_came_from_it(world, shared):
    name, both = ALPHA["id"], {"ALP.jpg": picture(1), "ALPalpha.jpg": picture(2)}
    for known, shown, after in (({}, picture(2), {}), ({"ALP": "a"}, picture(1), {"ALP": "a", name: "a"}), ({"ALP": "a", name: "b"}, picture(2), {"ALP": "a", name: "b"})):
        for file, content in both.items():
            (world.tmp / "sets" / file).write_bytes(content)
        sources.write_json(set_pictures._known_path(), known)
        for _ in range(2):
            adopt(world)
            assert shared(name) == shown and set_pictures._known() == after
    assert sorted(files(world).values()) == sorted([picture(2), picture(1), picture(2), picture(1)])  # each that was put aside is still there


def test_an_address_of_a_picture_that_is_gone_is_not_that_of_the_next_one(world, shared):
    (world.tmp / "sets" / "ALP.jpg").write_bytes(picture(1))
    sources.write_json(set_pictures._known_path(), {ALPHA["id"]: "gone"})
    adopt(world)
    assert shared(ALPHA["id"]) == picture(1) and set_pictures._known() == {}


def test_an_imported_set_that_shares_its_code_shows_its_picture_at_once(world, shared, monkeypatch):
    async def ensure(key, _url):
        path = image_manager.get_set_image_path(key)
        if not (world.tmp / "sets" / path.rsplit("/", 1)[1]).exists():
            set_pictures._save(OTHER, picture(7))
        return path

    monkeypatch.setattr(image_manager, "ensure_set_image", ensure)
    set_pictures._save(OTHER, picture(9))  # an earlier version kept the picture of the main set here
    for _ in range(2):
        asyncio.run(set_pictures.keep_imported(OTHER, "https://img.yugipedia.com/x.png"))
        assert shared(OTHER["id"]) == picture(7) and list(set_pictures._known()) == [OTHER["id"]]


def test_pictures_of_another_folder_are_left_alone(world, shared):
    (world.tmp / "sets" / "ALP.jpg").write_bytes(picture(9))
    set_picture_files.name_by_id(SHARING.values(), str(world.tmp / "elsewhere"))
    assert list(files(world)) == ["ALP.jpg"]


def test_what_an_earlier_version_kept_for_the_other_sets_of_a_code_is_not_shown(world, shared):
    (world.tmp / "sets" / "ALPmagazine-prize.jpg").write_bytes(picture(9))  # YGOPRODeck's picture of the main set
    assert shared(OTHER["id"]) is None
    sources.write_json(set_pictures._known_path(), {OTHER["id"]: "https://img.yugipedia.com/x.png"})
    assert shared(OTHER["id"]) == picture(9)


def test_a_missing_picture_is_fetched_for_the_main_set_only(world, shared):
    assert shared("ALP~magazine-prize") is None and world.asked == []
    assert shared("ALP~alpha-special-edition") == picture(1) and world.asked == [("set/ALP~alpha", None)]
    world.asked.clear()
    assert shared("ALP") == picture(1) and world.asked == []
    assert dict(world.run(set_pictures._from_ygoprodeck).counts) == {"there": 1}


def test_the_chosen_picture_of_each_set_stays(world, shared, monkeypatch):
    for one, shade in ((ALPHA, 40), (OTHER, 80)):
        monkeypatch.setitem(one, "picture", set_pictures.store_own(picture(shade)))
        set_pictures._save(one, picture(2))  # what is loaded later does not take its place
    chosen = [open(set_pictures.own_path(one["picture"]), "rb").read() for one in (ALPHA, OTHER)]
    assert shared("ALP") == shared("ALP~alpha") == chosen[0] and shared("ALP~magazine-prize") == chosen[1] != chosen[0]


def test_yugipedia_has_one_for_every_set(world, shared):
    (world.tmp / "sets" / "ALP.jpg").write_bytes(picture(9))
    adopt(world)
    world.answers[set_pictures.YUGIPEDIA_API] = answer(doc={"query": {"pages": [
        {"title": one["name"], "original": {"source": f"https://img.yugipedia.com/{one['id']}.png"}} for one in SHARING.values()]}})
    for shade, one in enumerate(SHARING, 50):
        world.answers[f"https://img.yugipedia.com/{one}.png"] = answer(picture(shade))
    assert dict(world.run(set_pictures._from_yugipedia).counts) == {"loaded": 3}
    assert [shared(one) for one in SHARING] == [loaded(50), loaded(51), loaded(52)] and shared("ALP") == loaded(50)


def test_without_the_list_of_sets_a_stored_picture_is_shown(world, shared, monkeypatch):
    async def offline(_ref):
        raise OSError("no list")

    monkeypatch.setattr(ygo_service, "get_set_info", offline)
    (world.tmp / "sets" / "ALP.jpg").write_bytes(picture(9))
    assert shared("ALP") == picture(9) and shared("BET") is None and shared("ALP~alpha") is None


@pytest.mark.parametrize("name, main, part", [
    ("Alpha: Special Edition", "Alpha", True), ("Alpha Sneak Peek Participation Card", "Alpha", True), ("Alpha 12", "Alpha 12 (POR)", True),
    ("Alpha (25th Anniversary Edition)", "Alpha", False), ("Alpha: 25th Anniversary Edition", "Alpha", False), ("Alpha 25th Anniversary Edition: Special Edition", "Alpha 25th Anniversary Edition", True),
    ("Alpha 12", "Alpha 1", False), ("Alpha Wave 2", "Alpha Wave 1", False), ("Alphabet", "Alpha", False), ("Alpha", "Alpha: Special Edition", False),
    ("Alpha", None, False), ("Alpha", "(2020)", False)])
def test_what_belongs_to_the_main_set(name, main, part):
    assert catalog_sets.belongs_to(name, main) is part


def test_a_picture_from_an_unknown_site_is_not_asked_for(world, monkeypatch):
    monkeypatch.setitem(SETS[0], "image", "http://192.168.1.1/a.jpg")
    assert world.run(set_pictures._from_ygoprodeck).state == "done"
    assert "http://192.168.1.1/a.jpg" not in [url for url, _ in world.asked]


def test_yugipedia_is_asked_for_originals_which_are_scaled_here(world):
    large = io.BytesIO()
    Image.new("RGBA", (2000, 3300), (9, 9, 9, 0)).save(large, "PNG")
    world.answers[set_pictures.YUGIPEDIA_API] = yugipedia(1)
    world.answers["https://img.yugipedia.com/1-a.png"] = world.answers["https://img.yugipedia.com/1-c.png"] = answer(large.getvalue())
    assert dict(world.run(set_pictures._from_yugipedia).counts) == {"loaded": 2, "without": 1}
    [asked] = [params for _, params in world.asked if params]
    assert asked["piprop"] == "original" and not any("size" in name for name in asked)
    with Image.open(io.BytesIO(file_of("AAA"))) as stored:
        assert stored.size == (630, 1040) and stored.getpixel((5, 5))[3] == 0  # still transparent


def test_a_busy_wiki_does_not_mean_that_no_set_has_a_picture(world):
    world.answers[set_pictures.YUGIPEDIA_API] = answer(doc={"error": {"code": "maxlag"}})
    run = world.run(set_pictures._from_yugipedia)
    assert run.state == "failed" and "busy" in run.error and not run.counts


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
