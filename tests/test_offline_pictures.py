"""Everything for offline use: only what is missing, politely, stoppable, and never a full disk. The source is a stand-in."""

import asyncio
import io
from types import SimpleNamespace

import pytest
from PIL import Image

from src.core.audit import audit
from src.services import image_sync, offline_pictures, sources
from src.services.image_manager import image_manager
from src.services.jobs import JobService
from src.services.ygo_api import ygo_service
from tests.test_web_app import make_card
from tests.web_helpers import WEB, server  # noqa: F401  (fixture)

SITE = "https://images.ygoprodeck.com/images"


def picture(width=200, height=300):
    out = io.BytesIO()
    Image.new("RGB", (width, height), "red").save(out, "JPEG")
    return out.getvalue()


@pytest.fixture
def world(tmp_path, monkeypatch):
    for name in ("images", "sets"):
        (tmp_path / name).mkdir()
        monkeypatch.setattr(image_manager, f"{name}_dir", str(tmp_path / name))
    audit.set_directory(str(tmp_path / "audit"))
    monkeypatch.setattr(sources, "SOURCES_DIR", str(tmp_path / "sources"))
    monkeypatch.setattr(sources, "SPACING", SimpleNamespace(wait=lambda source: 0, answered=lambda source: None))
    (tmp_path / "cards.json").write_text("[]")
    monkeypatch.setattr(ygo_service, "_get_db_file", lambda language="en": str(tmp_path / "cards.json"))
    cards = []
    for number in (1, 2, 3):
        card = make_card(number, f"Fictional Card {number}")
        card.card_images[0].image_url = f"{SITE}/cards/{number}.jpg"
        card.card_images[0].image_url_small = f"{SITE}/cards_small/{number}.jpg"
        cards.append(card)
    sets = [{"id": "AAA", "code": "AAA", "name": "First Set", "primary": True, "image": f"{SITE}/sets/AAA.jpg"},
            {"id": "BBB", "code": "BBB", "name": "Without", "primary": True, "image": None}]

    async def load(language="en"):
        return cards

    async def all_sets():
        return sets

    monkeypatch.setattr(offline_pictures.ygo_api, "SETS_FILE", str(tmp_path / "cards.json"))
    monkeypatch.setattr(ygo_service, "load_card_database", load)
    monkeypatch.setattr(ygo_service, "get_all_sets_info", all_sets)
    world = SimpleNamespace(asked=[], answers={}, waits=[], free=50_000_000_000, tmp=tmp_path, cards=cards, jobs=JobService(), on_ask=lambda url: None)

    class Client:
        def __init__(self, user_agent, allowed):
            assert allowed(SITE) and not allowed("https://example.com/1.jpg") and user_agent.startswith("OpenYuGi")

        async def get(self, url, params=None, max_bytes=0):
            world.asked.append(url.removeprefix(SITE + "/"))
            world.on_ask(url)
            answer = world.answers.get(world.asked[-1], picture())
            answer = answer.pop(0) if isinstance(answer, list) else answer
            if isinstance(answer, Exception):
                raise answer
            return answer if isinstance(answer, image_sync.HttpResponse) else image_sync.HttpResponse(200, {}, answer)

        async def close(self):
            pass

    async def pause(self, seconds):
        if seconds:
            world.waits.append(seconds)

    monkeypatch.setattr(image_sync, "AiohttpClient", Client)
    monkeypatch.setattr(offline_pictures, "jobs", world.jobs)
    monkeypatch.setattr(offline_pictures, "_free", lambda: world.free)
    monkeypatch.setattr(offline_pictures.Download, "_pause", pause)
    yield world
    audit.set_directory(None)


def run(world):
    async def whole():
        download = offline_pictures.Download()
        job = await download.start()
        await download._task
        return job

    return asyncio.run(whole())


def size():
    return asyncio.run(offline_pictures.Download().size())


def status(code, **headers):
    return image_sync.HttpResponse(code, headers, b"")


ALL = ["cards_small/1.jpg", "cards_small/2.jpg", "cards_small/3.jpg", "sets/AAA.jpg", "cards/1.jpg", "cards/2.jpg", "cards/3.jpg"]


def test_it_says_the_size_loads_only_what_is_missing_and_then_all_is_here(world):
    (world.tmp / "images" / "1.jpg").write_bytes(b"here")
    (world.tmp / "images" / "2_high.jpg").write_bytes(b"")  # an empty one is none
    before = size()
    assert before["has_lists"] and before["pictures"] == 6 and before["bytes"] == 2 * offline_pictures.SMALL + offline_pictures.SET + 3 * offline_pictures.LARGE
    assert before["seconds"] == round(6 * (sources.SOURCES["ygoprodeck"].pause + offline_pictures.ANSWER_SECONDS))
    assert before["needed_bytes"] == before["bytes"] + offline_pictures.SPARE and world.asked == []  # asking for the size loads nothing
    job = run(world)
    assert (job.state, job.done, job.total, dict(job.counts)) == ("done", 6, 6, {"loaded": 6}), job.error
    assert world.asked == ALL[1:] and (world.tmp / "images" / "1.jpg").read_bytes() == b"here"
    assert {one.name for one in (world.tmp / "images").iterdir()} == {f"{n}{s}.jpg" for n in (1, 2, 3) for s in ("", "_high")}
    assert (world.tmp / "sets" / "AAA.jpg").stat().st_size and size()["pictures"] == 0 and size()["needed_bytes"] == 0
    assert audit.query(entity_type="images")["items"][0]["summary"] == "Loaded 6 pictures for offline use"


def test_only_known_sites_are_asked(world):
    world.cards[0].card_images[0].image_url = "https://product-images.tcgplayer.com/1.jpg"
    world.cards[1].card_images[0].image_url_small = "http://192.0.2.1/2.jpg"
    run(world)
    assert "cards/1.jpg" not in world.asked and sorted(world.asked) == sorted(set(ALL) - {"cards/1.jpg", "cards_small/2.jpg"})


def test_stopped_it_goes_on_where_it_was(world, monkeypatch):
    async def stopped():
        download = offline_pictures.Download()
        job = await download.start()
        assert await download.start() is job  # a second press starts nothing
        world.on_ask = lambda url: len(world.asked) == 2 and world.jobs.cancel(job.id)
        await download._task
        return job

    job = asyncio.run(stopped())
    assert (job.state, job.counts["loaded"]) == ("cancelled", 2) and world.asked == ALL[:2]
    world.asked.clear()
    world.on_ask = lambda url: None
    assert run(world).state == "done" and world.asked == ALL[2:]


def test_stop_ends_a_wait_at_once(world, monkeypatch):
    monkeypatch.undo()
    download = offline_pictures.Download()

    async def waits():
        download._stop.set()
        await asyncio.wait_for(download._pause(600), 1)

    asyncio.run(waits())


def test_after_a_refusal_it_waits_minutes_and_goes_on(world):
    world.answers["cards_small/1.jpg"] = [status(403), picture()]
    world.answers["cards/1.jpg"] = [status(429, **{"Retry-After": "900"}), picture()]
    told = []
    world.jobs.tell = lambda job: told.append(job.step)
    job = run(world)
    assert job.state == "done" and job.counts["loaded"] == 7 and world.waits == [300, 900]
    assert "YGOPRODeck refuses at the moment, goes on in 5 min" in told
    assert not (world.tmp / "sources" / "status.json").exists()  # prices and cards are not held up by it


def test_a_site_that_goes_on_refusing_is_left_alone(world):
    world.answers = {name: status(403) for name in ALL}
    job = run(world)
    assert job.state == "failed" and "YGOPRODeck refuses at the moment" in job.error and world.waits == [300, 600, 1200, 1800]
    assert len(world.asked) == 5
    world.answers, world.asked[:] = {ALL[0]: status(429, **{"Retry-After": "86400"})}, []
    assert run(world).state == "failed" and len(world.asked) == 1


def test_errors_of_single_pictures_do_not_end_it(world):
    world.answers["cards_small/1.jpg"] = ConnectionError("gone")  # both times
    world.answers["cards_small/2.jpg"] = b"<html>Please sign in to this network"
    world.answers["cards_small/3.jpg"] = status(404)
    job = run(world)
    assert (job.state, dict(job.counts), job.done) == ("done", {"loaded": 4, "without": 2, "failed": 1}, 7), job.error
    assert world.asked.count("cards_small/1.jpg") == 2 and not (world.tmp / "images" / "3.jpg").exists()
    # What no source has is not asked for again for some weeks. The failed one is, and the one that was unreadable.
    assert (size()["pictures"], size()["not_available"]) == (2, 1)
    assert world.waits == [10]  # for the one without an answer


def many(world, monkeypatch, number=30):
    """So many more cards with small pictures that the source does not have, before the large ones."""
    monkeypatch.setattr(offline_pictures, "MOST_MISSING", 5)
    for one in range(100, 100 + number):
        card = make_card(one, f"Fictional Card {one}")
        card.card_images[0].image_url, card.card_images[0].image_url_small = "", f"{SITE}/cards_small/{one}.jpg"
        world.cards.append(card)
        world.answers[f"cards_small/{one}.jpg"] = status(404)


@pytest.mark.parametrize("nothing", [status(404), b"<html>Please sign in to this network"])
def test_a_source_that_has_nothing_any_more_ends_it_and_nothing_is_noted(world, monkeypatch, nothing):
    many(world, monkeypatch)
    before = size()["pictures"]
    world.on_ask = lambda url: world.answers.update({name: nothing for name in [*ALL, *world.answers]}) if len(world.asked) > 3 else None
    job = run(world)
    assert job.state == "failed" and "YGOPRODeck had none of the last 5 pictures" in job.error and world.waits == []
    assert len(world.asked) == 3 + 5 + 3  # the last ones are pictures that came before
    assert (size()["pictures"], size()["not_available"]) == (before - 3, 0)


def test_many_that_are_really_missing_do_not_stop_it(world, monkeypatch):
    many(world, monkeypatch, 12)
    world.answers["sets/AAA.jpg"] = status(404)
    job = run(world)
    assert (job.state, dict(job.counts)) == ("done", {"loaded": 6, "without": 13}), job.error
    assert (size()["pictures"], size()["not_available"]) == (0, 13)


def test_one_known_picture_that_is_gone_does_not_stop_every_run(world, monkeypatch):
    many(world, monkeypatch, 12)
    for number in (1, 2, 3):
        (world.tmp / "images" / f"{number}.jpg").write_bytes(b"here")
    world.answers.update({"cards_small/1.jpg": status(404), "cards_small/2.jpg": status(404)})
    job = run(world)
    assert (job.state, job.counts["without"], size()["not_available"]) == ("done", 12, 12), job.error


@pytest.mark.parametrize("number", [12, 3])  # after many in a row, and at the end
def test_a_refusal_of_the_known_picture_is_a_refusal(world, monkeypatch, number):
    many(world, monkeypatch, number)
    monkeypatch.setattr(offline_pictures, "CONTROLS", 1)
    refused = {name: [picture(), status(503), *[picture()] * 9] for name in ALL}
    world.answers.update(refused)
    job = run(world)
    assert (job.state, job.counts["without"], size()["not_available"]) == ("done", number, number), job.error
    assert world.waits and set(world.waits) == {300}


def test_a_picture_that_is_somewhere_else_is_left_out_without_waiting(world):
    world.answers["cards/2.jpg"] = image_sync.WrongAddress("Refusing to load from example.com")
    job = run(world)
    assert (job.state, dict(job.counts), world.waits) == ("done", {"loaded": 6, "without": 1}, [])
    assert size()["pictures"] == 1


def test_a_tiny_picture_is_not_kept(world):
    world.answers["cards_small/2.jpg"] = picture(1, 1)
    world.answers["cards/2.jpg"] = picture(60, 90)
    assert run(world).counts["without"] == 2 and not list((world.tmp / "images").glob("2*"))


def test_the_size_does_not_load_the_list_of_sets(world, monkeypatch):
    monkeypatch.setattr(offline_pictures.ygo_api, "SETS_FILE", str(world.tmp / "none.json"))

    async def never():
        raise AssertionError("asked")

    with monkeypatch.context() as only_here:
        only_here.setattr(ygo_service, "get_all_sets_info", never)
        assert (size()["pictures"], size()["has_lists"]) == (6, False)
    assert run(world).counts["loaded"] == 7  # but the start does


def test_the_disk_is_never_filled(world):
    world.free = size()["needed_bytes"] - 1
    with pytest.raises(offline_pictures.NotNow, match="free"):
        run(world)
    assert world.asked == []
    world.free += 1

    def fuller(_url):
        world.free = offline_pictures.SPARE - 1

    world.on_ask = fuller
    job = run(world)
    assert job.state == "failed" and "almost full" in job.error and len(world.asked) == 1


def test_a_picture_that_a_page_has_loaded_meanwhile_is_not_loaded_again(world):
    world.on_ask = lambda url: (world.tmp / "images" / "3.jpg").write_bytes(b"from a page")
    assert run(world).counts["there"] == 1 and "cards_small/3.jpg" not in world.asked


def test_it_ends_with_the_app_and_does_not_start_with_it(world):
    from src.services import background

    async def app():
        gate = asyncio.Event()
        download = offline_pictures.Download()
        download._one = lambda client, one: gate.wait()
        job = await download.start()
        await asyncio.sleep(0)
        await download.close()
        return job

    assert asyncio.run(app()).state == "cancelled"
    assert background._services[offline_pictures.KIND].start() is None
    assert offline_pictures.KIND not in offline_pictures.jobs._kinds


def test_only_an_admin_sees_and_starts_it(server, world):  # noqa: F811
    client = server.browser(signed_in=False)
    for scope in ("read", "write"):
        assert client.get("/api/v1/images/offline", headers=server.bearer(scope)).status_code == 403
        assert client.post("/api/v1/images/offline", headers=server.bearer(scope)).status_code == 403
    admin = server.bearer("admin")
    assert client.get("/api/v1/images/offline", headers=admin).json()["pictures"] == 7
    world.free = 0
    refused = client.post("/api/v1/images/offline", headers=admin)
    assert refused.status_code == 409 and "free" in refused.json()["detail"] and world.asked == []
    world.free = 50_000_000_000
    started = client.post("/api/v1/images/offline", headers=admin)
    assert started.status_code == 202 and started.json()["kind"] == "offline_pictures"
