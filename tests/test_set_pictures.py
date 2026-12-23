"""Set pictures as jobs: polite, stoppable, resumable, and a picture that is there is never lost. And the sample collection."""

import asyncio
import io
import json
import time
from datetime import date, timedelta
from types import SimpleNamespace

import pytest
from PIL import Image

from src.core import persistence as persistence_module
from src.core.audit import audit
from src.core.models import ApiCard
from src.core.persistence import PersistenceManager
from src.services import catalog_sets, product_picture, sample_generator, set_picture_files, set_pictures, sources
from src.services import set_picture_choice as choice
from src.services.image_manager import image_manager
from src.services.jobs import JobKind, JobService
from src.services.ygo_api import ygo_service
from tests.web_helpers import WEB, server  # noqa: F401  (fixture)

SETS = [{"id": code, "code": code, "name": name, "primary": True, "image": f"https://images.ygoprodeck.com/images/sets/{code}.jpg"}
        for code, name in (("AAA", "First Set"), ("BBB", "Second Set"), ("CCC", "Third | Set"))]


def picture(shade=0, height=300, width=200):
    out = io.BytesIO()
    Image.new("RGB", (width, height), (shade, 0, 0)).save(out, "PNG")
    return out.getvalue()


def loaded(shade=0):
    return set_pictures._prepared(picture(shade))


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
    world.answers[SETS[1]["image"]] = answer(picture(height=10, width=100))  # too small to be worth it
    run = world.run(set_pictures._from_ygoprodeck)
    assert (run.state, run.done, run.total, dict(run.counts)) == ("done", 3, 3, {"there": 1, "without": 1, "loaded": 1}), run.error
    assert file_of("AAA") == picture(9) and file_of("CCC") == loaded() and world.stored
    [entry] = audit.query(entity_type="images")["items"]
    assert entry["summary"] == "Loaded 1 set pictures from YGOPRODeck"


def yugipedia(shade):
    def pages(params):
        titles = params["titles"].split("|")
        assert titles == ["First Set", "Second Set", "Third Set"]
        return answer(doc={"query": {
            "redirects": [{"from": "First Set", "to": "First Set (TCG)"}],
            "pages": [{"title": "First Set (TCG)", "pageimage": f"AAA{shade}-BoosterEN.png"},
                      {"title": "Second Set", "missing": True}, {"title": "Third Set", "pageimage": f"CCC{shade}-BoosterEN.png"}]}})
    return pages


def test_yugipedia_takes_the_place_of_the_others_and_only_loads_new_ones_later(world):
    (world.tmp / "sets").mkdir()
    for code in ("AAA", "BBB", "CCC"):
        (world.tmp / "sets" / f"{code}.jpg").write_bytes(picture(9, 150, 100))
    world.answers[set_pictures.YUGIPEDIA_API] = yugipedia(1)
    world.answers[choice.address("AAA1-BoosterEN.png")] = answer(picture(50))
    world.answers[choice.address("CCC1-BoosterEN.png")] = answer(b"<html>not a picture")
    run = world.run(set_pictures._from_yugipedia)
    assert (run.state, dict(run.counts)) == ("done", {"loaded": 1, "without": 2}), run.error
    assert file_of("AAA") == loaded(50) and file_of("BBB") == file_of("CCC") == set_pictures._prepared(picture(9, 150, 100))  # nothing is lost
    world.asked.clear()
    assert dict(world.run(set_pictures._from_yugipedia).counts) == {"there": 1, "without": 2}
    assert [url for url, _ in world.asked] == [set_pictures.YUGIPEDIA_API, choice.address("CCC1-BoosterEN.png")]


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

    async def once(key, download, _address=""):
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
    assert {key: entry["from"] for key, entry in set_pictures._known().items()} == {ALPHA["id"]: "https://img.yugipedia.com/a.png", "ALP": "https://img.yugipedia.com/a.png", "X": "x"}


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
            assert shared(name) == shown and {key: entry["from"] for key, entry in set_pictures._known().items()} == after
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
    (world.tmp / "sets" / "ALP.jpg").write_bytes(picture(9, 150, 100))
    adopt(world)
    world.answers[set_pictures.YUGIPEDIA_API] = answer(doc={"query": {"pages": [
        {"title": one["name"], "pageimage": f"{one['id']}-BoosterEN.png"} for one in SHARING.values()]}})
    for shade, one in enumerate(SHARING, 50):
        world.answers[choice.address(f"{one}-BoosterEN.png")] = answer(picture(shade))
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
    drawn = Image.new("RGBA", (2000, 3300), (0, 0, 0, 0))
    drawn.paste((9, 9, 9, 255), (100, 100, 1900, 3200))
    drawn.save(large, "PNG")
    world.answers[set_pictures.YUGIPEDIA_API] = yugipedia(1)
    world.answers[choice.address("AAA1-BoosterEN.png")] = world.answers[choice.address("CCC1-BoosterEN.png")] = answer(large.getvalue())
    assert dict(world.run(set_pictures._from_yugipedia).counts) == {"loaded": 2, "without": 1}
    [asked] = [params for _, params in world.asked if params]
    assert asked["piprop"] == "name" and not any("size" in name for name in asked)
    with Image.open(io.BytesIO(file_of("AAA"))) as stored:
        assert stored.size == (604, 1040)  # the product without the empty border


def pages(**files):
    """An answer of Yugipedia: for each set of ``SETS`` its files, the first one is that of the article."""
    names = {"AAA": "First Set", "BBB": "Second Set", "CCC": "Third Set", "SNEAK": "First Set Sneak Peek Participation Card"}
    return answer(doc={"query": {"pages": [{"title": names[code], "pageimage": own[0].replace(" ", "_"), "images": [{"title": f"File:{one}"} for one in own]}
                                           for code, own in files.items()]}})


def test_a_file_that_nobody_uploaded_leaves_the_next_one(world):
    world.answers[set_pictures.YUGIPEDIA_API] = pages(AAA=["AAA-LogoEN.png", "AAA-BoosterEN.png", "AAA-BoxEN.png"])
    world.answers[choice.address("AAA-BoosterEN.png")] = answer(status=404)
    world.answers[choice.address("AAA-BoxEN.png")] = answer(picture(77))
    assert dict(world.run(set_pictures._from_yugipedia).counts) == {"loaded": 1, "without": 2} and file_of("AAA") == loaded(77)


def test_the_picture_that_is_here_stays_if_it_is_much_larger(world):
    (world.tmp / "sets").mkdir()
    (world.tmp / "sets" / "AAA.jpg").write_bytes(picture(9, height=600, width=400))
    world.answers[set_pictures.YUGIPEDIA_API] = pages(AAA=["AAA-BoosterEN.png"])
    for _ in range(2):  # nor is it asked for again
        world.run(set_pictures._from_yugipedia)
        assert file_of("AAA") == set_pictures._prepared(picture(9, height=600, width=400))
    assert [url for url, _ in world.asked].count(choice.address("AAA-BoosterEN.png")) == 1


def test_a_scaled_picture_of_an_earlier_version_is_not_loaded_again(world):
    set_pictures._save(SETS[0], picture(9))
    sources.write_json(set_pictures._known_path(), {"AAA": "https://ms.yugipedia.com/thumb/a/ab/AAA-BoosterEN.png/500px-AAA-BoosterEN.png"})
    world.answers[set_pictures.YUGIPEDIA_API] = pages(AAA=["AAA-BoosterEN.png"])
    assert world.run(set_pictures._from_yugipedia).counts["there"] == 1 and file_of("AAA") == loaded(9)
    assert set_pictures._known()["AAA"]["from"] == choice.address("AAA-BoosterEN.png")


def test_a_logo_is_not_shown_where_the_main_set_has_its_product(world, monkeypatch):
    sneak = {"id": "SNEAK", "code": "SNK", "name": "First Set Sneak Peek Participation Card", "primary": True}
    both = {**SETS[0], "id": "AAA"}, sneak

    async def info(ref):
        return next(one for one in both if one["id"] == ref)

    async def sets():
        return list(both)

    monkeypatch.setattr(ygo_service, "get_set_info", info)
    monkeypatch.setattr(ygo_service, "get_all_sets_info", sets)
    set_pictures._save(SETS[0], picture(1))
    set_pictures._save(sneak, picture(2))
    sources.write_json(set_pictures._known_path(), {"SNEAK": choice.address("SNK-LogoEN.png")})  # from an earlier version
    assert open(asyncio.run(set_pictures.shown_path("SNEAK", None)), "rb").read() == picture(1)
    world.answers[set_pictures.YUGIPEDIA_API] = answer(doc={"query": {"pages": [{"title": sneak["name"], "pageimage": "SNK-LogoDE.png"}]}})
    world.run(set_pictures._from_yugipedia)
    assert choice.address("SNK-LogoDE.png") not in [url for url, _ in world.asked]
    monkeypatch.setitem(sneak, "picture", set_pictures.store_own(picture(3)))  # what the person chose is no logo
    assert asyncio.run(set_pictures.shown_path("SNEAK", None)) == set_pictures.own_path(sneak["picture"])


@pytest.fixture
def daily(world, monkeypatch):
    """``daily(day)`` is one look by itself on that day: what it loaded, and which sets it asked for."""
    def on(day):
        class Today(date):
            @classmethod
            def today(cls):
                return day

        monkeypatch.setattr(set_pictures, "date", Today)
        world.asked.clear()
        counts = asyncio.run(set_pictures.look(lambda _text: None))
        return counts, [title for _, params in world.asked if params for title in params["titles"].split("|")]

    return on


def test_every_day_a_few_sets_get_their_picture_by_themselves(world, daily, monkeypatch):
    for one, day in zip(SETS, ("2010-01-01", "2020-01-01", "2015-01-01")):
        monkeypatch.setitem(one, "date", day)
    monkeypatch.setitem(SETS[1], "picture", "chosen.jpg")
    monkeypatch.setattr(set_pictures, "A_DAY", 1)
    (world.tmp / "sets").mkdir()
    (world.tmp / "sets" / "CCC.jpg").write_bytes(picture(9, 150, 100))
    world.answers[set_pictures.YUGIPEDIA_API] = pages(AAA=["AAA-BoosterEN.png"], CCC=["CCC-BoosterEN.png"])
    first = date(2026, 1, 1)
    # First what shows nothing. A set with a chosen picture needs none.
    assert daily(first) == ({"loaded": 1}, ["First Set", "Third Set"]) and file_of("CCC") == picture(9, 150, 100)
    assert daily(first) == ({"loaded": 1}, ["Third Set"]) and file_of("CCC") == loaded()
    assert daily(first + timedelta(days=400)) == ({}, [])


def test_sets_that_somebody_looked_at_come_first(world, daily, shared, monkeypatch):
    monkeypatch.setattr(set_pictures, "_viewed", set())
    monkeypatch.setattr(set_pictures, "A_DAY", 1)
    assert [one["key"] for one in set_pictures._due(set_pictures._sets(), date.today())][0] != OTHER["id"]
    shared(OTHER["id"])
    world.answers[set_pictures.YUGIPEDIA_API] = pages()
    assert daily(date(2026, 1, 1))[1][0] == OTHER["name"]


def test_a_set_without_a_picture_is_looked_for_again_after_some_weeks(world, daily, monkeypatch):
    monkeypatch.setattr(set_pictures, "_sets", lambda: [{**SETS[0], "key": "AAA", "date": "2026-01-10"}])
    world.answers[set_pictures.YUGIPEDIA_API] = pages(AAA=["AAA-LogoEN.png"])
    world.answers[choice.address("AAA-LogoEN.png")] = answer(picture(5))
    first = date(2026, 1, 1)
    assert daily(first)[0] == {"loaded": 1}  # better the logo than nothing
    assert daily(first + timedelta(days=20)) == ({}, [])
    world.answers[set_pictures.YUGIPEDIA_API] = pages(AAA=["AAA-BoosterEN.png", "AAA-LogoEN.png"])
    assert daily(first + timedelta(days=21))[0] == {"loaded": 1} and file_of("AAA") == loaded()
    assert daily(first + timedelta(days=42))[0] == {"there": 1}  # still new, its picture may change
    assert daily(first + timedelta(days=400)) == ({}, [])


@pytest.mark.parametrize("first, others, products, signs", [
    ("AAA-BoosterEN.png", ["AAA-BoosterDE.png", "AAA-BoxEN.png"], ["AAA-BoosterEN.png", "AAA-BoxEN.png", "AAA-BoosterDE.png"], []),
    ("AAA-BoxEN.png", ["AAA-BoosterEN.png"], ["AAA-BoxEN.png", "AAA-BoosterEN.png"], []),  # the article knows best
    ("AAA-LogoEN.png", ["AAA-SneakEN.png", "AAA-DeckEN.png"], ["AAA-DeckEN.png"], ["AAA-LogoEN.png", "AAA-SneakEN.png"]),
    ("YF06-PromoJP.png", ["YF06-PromoEN.png"], ["YF06-PromoEN.png", "YF06-PromoJP.png"], []),
    ("Yu-Gi-Oh!_TCG_new_logo.jpg", ["Zexalfrlogo.png", "Flag of France.svg"], [], []),
    ("Yu-Gi-Oh!_Double_Pack.jpg", [], ["Yu-Gi-Oh! Double Pack.jpg"], []),
    ("SJ_8.7.png", [], ["SJ 8.7.png"], []), (None, [], [], []), (None, ["OP06-BoosterEN.png"], ["OP06-BoosterEN.png"], [])])
def test_which_file_shows_a_set(first, others, products, signs):
    page = {"pageimage": first, "images": [{"title": f"File:{one}"} for one in others]}
    assert choice.files_of(page) == (products, signs)


@pytest.mark.parametrize("name, code, main", [
    ("Alpha Set Sneak Peek Participation Card", "SP1", "Alpha Set"), ("Alpha Set: Special Edition", "ALP", "Alpha Set"), ("Alpha Set 2", "AL2", None),
    ("Alpha Set 2: Special Edition", "AL2", "Alpha Set 2"), ("Alpha Set 3: Special Edition", "AL3", None), ("Alpha Set: Gamma", "GAM", None),
    ("Alpha Set Mega Pack", "MP1", "Alpha Set"), ("Alpha Set (POR)", "ALP", "Alpha Set"), ("Beta Pack 7 (POR)", "BP7", "Beta Pack 7"), ("Alpha Set Wave 2", "ALP", "Alpha Set")])
def test_which_set_stands_for_another(name, code, main):
    sets = [{"name": "Alpha Set", "code": "ALP"}, {"name": "Beta Pack 7", "code": "BP7"}, *([{"name": "Alpha Set 2", "code": "AL2"}] if code == "AL2" and main else [])]
    found = choice.mains([*sets, {"name": name, "code": code, "id": "this"}]).get("this")
    assert (found and found["name"]) == main


REAL = {  # code: name, and the code of the set whose product stands for it
    "HA01": ("Hidden Arsenal", None), "HA02": ("Hidden Arsenal 2", None), "HA03": ("Hidden Arsenal 3", None), "HA04": ("Hidden Arsenal 4: Trishula's Triumph", None),
    "HA05": ("Hidden Arsenal 5: Steelswarm Invasion", None), "HA06": ("Hidden Arsenal 6: Omega Xyz", None), "HA07": ("Hidden Arsenal 7: Knight of Stars", None),
    "HAC1": ("Hidden Arsenal: Chapter 1", None), "H5SE": ("Hidden Arsenal 5: Steelswarm Invasion: Special Edition", "HA05"), "HASE": ("Hidden Arsenal: Special Edition", "HA01"),
    "GLD1": ("Gold Series", None), "GLD2": ("Gold Series 2009", None), "GLD3": ("Gold Series 3", None), "GLD4": ("Gold Series 4: Pyramids Edition", None), "GLD5": ("Gold Series: Haunted Mine", None),
    "LC01": ("Legendary Collection", None), "LC02": ("Legendary Collection 2: The Duel Academy Years", None), "LC03": ("Legendary Collection 3: Yugi's World", None),
    "LC05": ("Legendary Collection 5D's", None), "LC06": ("Legendary Collection Kaiba", None), "LCKC": ("Legendary Collection Kaiba Mega Pack", "LC06"), "LCYW": ("Legendary Collection 3: Yugi's World Mega Pack", "LC03"),
    "LEDU": ("Legendary Duelists", None), "LED2": ("Legendary Duelists: Ancient Millennium", None), "LED7": ("Legendary Duelists: Rage of Ra", None), "LDS1": ("Legendary Duelists: Season 1", None),
    "DRLG": ("Dragons of Legend", None), "DRL2": ("Dragons of Legend 2", None), "DRL3": ("Dragons of Legend: Unleashed", None), "DLCS": ("Dragons of Legend: The Complete Series", None),
    "DP04": ("Duelist Pack: Jaden Yuki", None), "DP06": ("Duelist Pack: Jaden Yuki 3", None), "DP08": ("Duelist Pack: Yusei", None), "DP09": ("Duelist Pack: Yusei 2", None),
    "RP01": ("Retro Pack", None), "RP02": ("Retro Pack 2", None), "PGLD": ("Premium Gold", None), "PGL2": ("Premium Gold: Return of the Bling", None),
    "RA01": ("25th Anniversary Rarity Collection", None), "RA02": ("25th Anniversary Rarity Collection II", None), "MAGO": ("Maximum Gold", None), "MGED": ("Maximum Gold: El Dorado", None),
    "GFTP": ("Ghosts From the Past", None), "GFP2": ("Ghosts From the Past: The 2nd Haunting", None), "SDK": ("Starter Deck: Kaiba", None), "YSKR": ("Starter Deck: Kaiba Reloaded", None),
    "CRV": ("Cybernetic Revolution", None), "SP1": ("Cybernetic Revolution Sneak Peek Participation Card", "CRV"), "SBSC": ("Speed Duel: Scars of Battle", None),
    "EVSD": ("Speed Duel: Scars of Battle Launch Event participation card", "SBSC"), "TN19": ("2019 Gold Sarcophagus Tin", None), "MP19": ("2019 Gold Sarcophagus Tin Mega Pack", "TN19"),
}


def test_a_product_of_its_own_never_shows_the_first_of_its_series():
    found = choice.mains([{"code": code, "name": name} for code, (name, _) in REAL.items()])
    assert {code: main["code"] for code, main in found.items()} == {code: main for code, (_, main) in REAL.items() if main}


def test_the_address_of_a_file():
    assert choice.address("DUDE-DeckEN.png") == "https://img.yugipedia.com/5/50/DUDE-DeckEN.png"
    assert choice.address("Yu-Gi-Oh! Double Pack.jpg") == "https://img.yugipedia.com/c/cf/Yu-Gi-Oh%21_Double_Pack.jpg"


sees_edges = pytest.mark.skipif(product_picture.cv2 is None, reason="needs OpenCV")


def test_without_opencv_a_picture_only_loses_its_transparent_border(monkeypatch):
    monkeypatch.setattr(product_picture, "cv2", None)
    two = [(10, 10, 120, 210), (150, 10, 260, 210)]
    assert drawing((300, 250), two, **CLEAR_AROUND)[0] == (250, 200) and drawing((300, 250), two, **WHITE_AROUND) == ((300, 250), 255)


def drawing(size, boxes, background, mode="RGB"):
    out, drawn = io.BytesIO(), Image.new(mode, size, background)
    for box in boxes:
        drawn.paste((20, 40, 90, 255)[:len(mode)], box)
    drawn.save(out, "PNG")
    with Image.open(io.BytesIO(product_picture.prepare(out.getvalue()))) as stored:
        return stored.size, stored.convert("RGBA").getpixel((0, 0))[3]


CLEAR_AROUND = {"mode": "RGBA", "background": (0, 0, 0, 0)}
WHITE_AROUND = {"mode": "RGB", "background": (255, 255, 255)}


@sees_edges
@pytest.mark.parametrize("around", [CLEAR_AROUND, WHITE_AROUND])
def test_one_pack_of_a_picture_with_several(around):
    three = [(10, 10, 120, 210), (150, 10, 260, 210), (290, 10, 400, 210)]
    assert drawing((410, 220), three, **around)[0] == (110, 200)
    assert drawing((410, 440), [*three, (10, 230, 120, 430), (150, 230, 260, 430)], **around)[0] == (110, 200)


@pytest.mark.parametrize("boxes", [
    [(10, 10, 120, 210), (150, 10, 300, 210)],  # a pack beside a box
    [(10, 10, 200, 210), (230, 10, 420, 210)],  # two tins
    [(10, 10, 120, 210), (118, 10, 228, 210)],  # they overlap
])
def test_a_picture_of_other_things_stays_whole(boxes):
    left, top, right, bottom = min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)
    assert drawing((430, 220), boxes, **CLEAR_AROUND)[0] == (right - left, bottom - top)


@sees_edges
def test_a_white_background_goes_only_where_the_edge_is_sure():
    size, corner = drawing((300, 400), [(50, 50, 250, 350)], **WHITE_AROUND)
    assert size == (200, 300) and corner < 255
    assert drawing((400, 400), [(50, 50, 100, 350), (100, 300, 350, 350)], **WHITE_AROUND) == ((300, 300), 255)  # an L: it may have run into it
    assert drawing((300, 400), [(0, 0, 300, 380)], **WHITE_AROUND)[0] == (300, 400)  # no border around it


@sees_edges
def test_bites_in_the_silver_ends_of_a_pack_are_filled():
    out, drawn = io.BytesIO(), Image.new("RGB", (300, 500), (255, 255, 255))
    drawn.paste((20, 40, 90), (30, 30, 270, 470))
    drawn.paste((255, 255, 255), (120, 30, 128, 60))
    drawn.save(out, "PNG")
    with Image.open(io.BytesIO(product_picture.prepare(out.getvalue()))) as stored:
        assert stored.size == (240, 440) and stored.getpixel((94, 15))[3] == 255 and stored.getpixel((0, 0))[3] < 255


@sees_edges
def test_a_product_may_reach_the_edges_and_packs_may_touch_at_their_corners():
    size, corner = drawing((300, 400), [(0, 20, 300, 380), (20, 0, 280, 400)], **WHITE_AROUND)
    assert size == (300, 400) and corner < 255
    assert drawing((340, 200), [(0, 0, 110, 200), (115, 0, 225, 200), (230, 0, 340, 200), (0, 0, 340, 10)], **CLEAR_AROUND)[0] == (110, 200)


@sees_edges
def test_an_open_box_stands_free_if_it_is_dark_all_around_and_stays_whole_if_not():
    steps = [(50, 50, 350, 250), (200, 250, 350, 350)]
    size, corner = drawing((400, 400), steps, **WHITE_AROUND)
    assert size == (300, 300) and corner < 255
    out, drawn = io.BytesIO(), Image.new("RGB", (400, 400), (255, 255, 255))
    for box in steps:
        drawn.paste((235, 235, 235), box)
    drawn.save(out, "PNG")
    with Image.open(io.BytesIO(product_picture.prepare(out.getvalue()))) as stored:
        assert stored.size == (300, 300) and stored.mode == "RGB"


def test_nothing_that_is_here_is_lost(world, shared):
    good, logo = picture(4), choice.address("ALP-LogoEN.png")
    world.answers[logo] = answer(picture(5, 900, 500))
    part = {**SHARING["ALP~alpha-special-edition"], "key": "ALP~alpha-special-edition"}
    for one, known in ((part, choice.address("ALP-SpecialEditionEN.png")), ({**ALPHA, "key": ALPHA["id"]}, None), ({**ALPHA, "key": ALPHA["id"]}, choice.address("ALP-BoosterEN.png"))):
        for listed in ([], [set_pictures.Offer(logo, set_pictures.SIGN)]):  # the article is missing today, or has only a logo
            set_pictures._save(one, good)
            sources.write_json(set_pictures._known_path(), {one["key"]: known} if known else {})
            set_pictures._load(one, {"yugipedia": listed})
            assert open(set_pictures.loaded_path(one), "rb").read() == set_pictures._prepared(good)
    assert world.asked == []


def test_another_language_replaces_no_english_picture(world):
    one = {**SETS[0], "key": "AAA"}
    out, drawn = io.BytesIO(), Image.new("RGB", (400, 700), (255, 255, 255))
    drawn.paste((235, 235, 235), (0, 0, 200, 600))  # it stays on white, which counts little
    drawn.save(out, "PNG")
    set_pictures._save(one, out.getvalue())
    world.answers["https://img.yugipedia.com/yugipedia-AAA-BoosterJP.png"] = answer(picture(5, 900, 500))
    for known in ({}, {"AAA": choice.address("AAA-BoosterEN.png")}):
        sources.write_json(set_pictures._known_path(), known)
        set_pictures._load(one, offers(yugipedia=[("AAA-BoosterJP", set_pictures.FOREIGN)]))
        assert world.asked == [] and file_of("AAA") == set_pictures._prepared(out.getvalue())


def test_what_an_earlier_version_loaded_is_not_asked_for_every_day(world, daily, monkeypatch):
    monkeypatch.setattr(set_pictures, "_sets", lambda: [{**SETS[0], "key": "AAA", "date": "2010-01-01"}])
    set_pictures._save(SETS[0], picture(1))
    sources.write_json(set_pictures._known_path(), {"AAA": choice.address("AAA-BoosterEN.png")})
    world.answers[set_pictures.YUGIPEDIA_API] = pages(AAA=["AAA-BoosterEN.png"])
    assert daily(date(2026, 1, 1)) == ({"there": 1}, ["First Set"])
    assert daily(date(2026, 1, 2)) == ({}, [])


def test_a_picture_that_a_page_loaded_after_a_look_is_prepared_too(world):
    one = {**SETS[0], "key": "AAA"}
    set_pictures._load(one, {"yugipedia": []})
    set_pictures._save(one, picture(3))  # as YGOPRODeck sends it
    set_pictures._load(one, {"yugipedia": []})
    assert file_of("AAA") == set_pictures._prepared(picture(3))


def test_a_picked_file_replaces_the_one_that_the_rule_found(world, daily, monkeypatch):
    monkeypatch.setattr(choice, "CHOSEN", {"AAA": "AAA-DeckAU.png", "CCC": None})
    sets = [{**one, "key": one["code"], "date": "2010-01-01"} for one in (SETS[0], SETS[2])]
    monkeypatch.setattr(set_pictures, "_sets", lambda: sets)
    for one, name in zip(sets, ("AAA-DeckEN.png", "CCC-EN001.png")):
        set_pictures._save(one, picture(1))
        sources.write_json(set_pictures._known_path(), {**set_pictures._known(), one["key"]: {"from": choice.address(name), "at": "2025-12-01", "tried": {"yugipedia": choice.address(name)}, "worth": 1.0}})
    world.answers[set_pictures.YUGIPEDIA_API] = pages(AAA=["AAA-DeckEN.png", "AAA-DeckAU.png"], CCC=["CCC-EN001.png"])
    world.answers[choice.address("AAA-DeckAU.png")] = answer(picture(7))
    daily(date(2026, 1, 1))
    assert file_of("AAA") == loaded(7)
    world.run(set_pictures._from_yugipedia)
    assert set_pictures.loaded_path(sets[1]) is None and file_of("AAA") == loaded(7)  # a card is no picture of the product


def test_a_thumbnail_of_ygoprodeck_is_not_kept(world):
    world.answers[SETS[1]["image"]] = answer(picture(height=178, width=100))
    assert dict(world.run(set_pictures._from_ygoprodeck).counts)["without"] == 1


def test_a_look_that_finds_nothing_brings_no_wrong_picture_back(world, shared):
    set_pictures._save(OTHER, picture(9))  # an earlier version kept that of the main set here
    assert set_pictures._load({**OTHER, "key": OTHER["id"]}, {"yugipedia": []}) == "without" and shared(OTHER["id"]) is None


def test_the_daily_look_counts_what_it_asks_for_and_leaves_the_early_question(world, daily, monkeypatch):
    many = [{"code": f"S{number}", "key": f"S{number}", "name": f"Set {number}"} for number in range(120)]
    monkeypatch.setattr(set_pictures, "_sets", lambda: many)
    early, fetch = [], sources.fetch
    monkeypatch.setattr(sources, "fetch", lambda url, *args, early_=early, **more: early_.append(more.get("early", False)) or fetch(url, *args, **more))

    def listed(params):
        return answer(doc={"query": {"pages": [{"title": title, "pageimage": f"{title}-BoosterEN.png"} for title in params["titles"].split("|")]}})

    world.answers[set_pictures.YUGIPEDIA_API] = listed
    for one in many:
        world.answers[choice.address(f"{one['name']}-BoosterEN.png")] = answer(b"<html>not a picture")
    daily(date(2026, 1, 1))
    assert len([url for url, _ in world.asked if url != set_pictures.YUGIPEDIA_API]) == set_pictures.A_DAY and not any(early)
    early.clear()
    world.run(set_pictures._from_yugipedia)
    assert early[0] is True


@pytest.mark.parametrize("more", [lambda number: {"imcontinue": "1|x"}, lambda number: {"imcontinue": f"{number}|x"}])
def test_an_answer_that_never_ends_is_left(world, more):
    world.answers[set_pictures.YUGIPEDIA_API] = lambda _params: answer(doc={"continue": more(len(world.asked)), "query": {"pages": [{"title": "First Set", "pageimage": "a.png"}]}})
    assert list(set_pictures._pages([{**SETS[0], "key": "AAA"}])) == ["AAA"] and len(world.asked) <= set_pictures.PARTS


def test_which_sets_belong_together_is_worked_out_once_per_list(monkeypatch):
    worked, mains = [], choice.mains
    monkeypatch.setattr(choice, "mains", lambda sets: worked.append(1) or mains(sets))
    monkeypatch.setattr(set_pictures, "_worked_out", (None, {}))
    sets = [{"id": "a", "code": "A", "name": "Alpha"}, {"id": "b", "code": "A", "name": "Alpha: Special Edition"}]
    for _ in range(3):
        assert set_pictures._mains([dict(one) for one in sets]) == {"b": sets[0]}
    assert len(worked) == 1 and set_pictures._mains(sets[1:]) == {} and len(worked) == 2


def offers(**by_source):
    return {source: [set_pictures.Offer(f"https://img.yugipedia.com/{source}-{name}.png", worth) for name, worth in listed] for source, listed in by_source.items()}


def test_the_better_picture_is_taken_whatever_source_it_is_from(world):
    one = {**SETS[0], "key": "AAA"}
    world.answers.update({"https://img.yugipedia.com/one-small.png": answer(picture(1, 150, 100)), "https://img.yugipedia.com/two-large.png": answer(picture(2, 900, 500)),
                          "https://img.yugipedia.com/three-other.png": answer(picture(3, 900, 500)), "https://img.yugipedia.com/one-german.png": answer(picture(4, 900, 500))})
    both = offers(one=[("small", 1.0)], two=[("large", 1.0)])
    assert set_pictures._load(one, both) == "loaded" and file_of("AAA") == set_pictures._prepared(picture(2, 900, 500))
    world.asked.clear()
    assert set_pictures._load(one, both) == "there" and world.asked == []  # nothing is loaded twice
    more = {**both, **offers(three=[("other", 1.0)])}  # a further source: only its picture is loaded, and one just as good changes nothing
    assert set_pictures._load(one, more) == "there" and [address for address, _ in world.asked] == ["https://img.yugipedia.com/three-other.png"]
    assert set_pictures._known()["AAA"]["from"] == "https://img.yugipedia.com/two-large.png"


def test_an_english_picture_takes_the_place_of_one_in_another_language(world):
    one = {**SETS[0], "key": "AAA"}
    world.answers.update({"https://img.yugipedia.com/one-german.png": answer(picture(4, 900, 500)), "https://img.yugipedia.com/one-english.png": answer(picture(5, 900, 500))})
    german = ("german", set_pictures.FOREIGN)
    assert set_pictures._load(one, offers(one=[german])) == "loaded"
    assert set_pictures._load(one, offers(one=[("english", 1.0), german])) == "loaded"
    assert file_of("AAA") == set_pictures._prepared(picture(5, 900, 500))


def test_an_english_picture_takes_the_place_of_a_much_larger_one_in_another_language(world):
    one = {**SETS[0], "key": "AAA"}
    world.answers.update({"https://img.yugipedia.com/one-german.png": answer(picture(4, 900, 500)), "https://img.yugipedia.com/one-english.png": answer(picture(5, 200, 150))})
    german = ("german", set_pictures.FOREIGN)
    set_pictures._load(one, offers(one=[german]))
    assert set_pictures._load(one, offers(one=[("english", 1.0), german])) == "loaded"
    assert file_of("AAA") == set_pictures._prepared(picture(5, 200, 150))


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


# Their rights are tested above, and those of the offline download in tests/test_offline_pictures.py.
SAMPLE_AND_SET_PICTURES = {("POST", "/api/v1/images/sets"), ("POST", "/api/v1/collections/sample"), ("GET", "/api/v1/images/offline"), ("POST", "/api/v1/images/offline")}
