"""Official ban lists: a bad download never replaces a good list, every change can go back, and the sites are asked politely."""

import asyncio
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.core.models import ApiCard
from src.services import banlist_service as bans
from src.services import deck_rules, sources
from src.services.sources import Response, SourceClient, SourceError, SourceStore, UpdateSettings

SIZES = {"TCG": 200, "OCG": 180, "Goat": 73, "Genesys": 600}
FAMILIES = tuple(SIZES)
DAY = "2026-11-01"


class Site:
    """YGOPRODeck and Konami with invented cards."""

    def __init__(self):
        self.cards = {family: {str(n): "10" if family == "Genesys" else "Limited" for n in range(1, size + 1)} for family, size in SIZES.items()}
        self.day, self.asked, self.status, self.headers, self.broken = DAY, [], {}, {}, {}

    async def __call__(self, url, params, headers):
        assert headers["User-Agent"].startswith("OpenYuGi/")
        what = {"genesys": "Genesys", "limited": "date"}.get(url.rstrip("/").rsplit("/", 1)[-1]) or {"tcg": "TCG", "ocg": "OCG", "goat": "Goat"}[params["banlist"]]
        self.asked.append(what)
        if what in self.status:
            return Response(self.status[what], self.headers, b"")
        if what in self.broken:
            return Response(200, {}, self.broken[what])
        if what == "date":
            body = f'<a href="/list_{self.day}/">' if self.day else "<p>Lists</p>"
        elif what == "Genesys":
            rows = "".join(f"<tr><td>Card {n}</td><td>{points}</td></tr>" for n, points in self.cards[what].items())
            body = f"<table>{rows}</table>"
        else:
            body = json.dumps({"data": [{"id": int(n), "banlist_info": {f"ban_{what.lower()}": limit}} for n, limit in self.cards[what].items()]})
        return Response(200, {}, body.encode())


@pytest.fixture
def world(tmp_path, monkeypatch):
    site, waits = Site(), []

    async def sleep(seconds):
        waits.append(seconds)

    async def loaded(*_):
        return []

    folder = tmp_path / "bans"
    monkeypatch.setattr(bans, "BANLIST_DIR", str(folder))
    names = {f"Card {n}": SimpleNamespace(id=n) for n in range(1, 700)}
    monkeypatch.setattr(bans, "ygo_service", SimpleNamespace(load_card_database=loaded, search_by_name=names.get))
    config = SimpleNamespace(config={}, _lock=sources.lock_for(str(tmp_path / "config")), save_config=lambda: None)
    clock = SimpleNamespace(now=sources.now())
    client = SourceClient(SourceStore(str(tmp_path / "sources")), UpdateSettings(config), site, sleep, lambda: clock.now)
    service = bans.BanlistService(client)
    job, = service.jobs()

    def fetch():
        return asyncio.run(job.run(lambda _: None))

    def fails():
        with pytest.raises(SourceError) as failed:
            fetch()
        return str(failed.value)

    return SimpleNamespace(site=site, waits=waits, service=service, job=job, fetch=fetch, fails=fails, folder=folder, client=client, clock=clock,
                           files=lambda: {p.name: p.read_bytes() for p in folder.iterdir()}, settings=client.settings, tmp=tmp_path)


def _today(monkeypatch, day):
    monkeypatch.setattr(bans, "_today", lambda: day)


def _some(family, count, value=None):
    return {str(n): value or ("10" if family == "Genesys" else "Limited") for n in range(1, count + 1)}


def test_the_four_lists_with_the_day_they_count_from_or_were_first_seen(world, monkeypatch):
    _today(monkeypatch, "2026-12-22")
    assert world.fetch() == {"TCG": DAY, "OCG": "2026-12-22", "Goat": "2005-04-01", "Genesys": "2026-12-22"}
    monkeypatch.setattr(bans, "DATA_DIR", str(world.tmp))
    lists = {entry.family: entry for entry in deck_rules.BanLists().all()}
    assert {family for family, entry in lists.items() if entry.date_seen} == {"OCG", "Genesys"}
    assert lists["OCG"].cards == 180 and lists["Genesys"].kind == "points" and not any(entry.unclear for entry in lists.values())
    assert world.job.every.days == 7 and world.job.also == ("konami",)


def test_the_same_content_later_makes_no_new_list_and_asks_for_no_date(world, monkeypatch):
    _today(monkeypatch, "2026-12-22")
    world.fetch()
    files, world.site.day = world.files(), None
    _today(monkeypatch, "2026-12-29")
    world.site.asked.clear()
    world.fetch()
    assert world.files() == files and "date" not in world.site.asked and len(world.service.changes()) == 4


@pytest.mark.parametrize("installed", [True, False], ids=["with lists", "new installation"])
@pytest.mark.parametrize("family", FAMILIES)
@pytest.mark.parametrize("cards", [3, 0, "half", "wrong"])
def test_a_bad_answer_changes_no_file_and_is_an_error(world, family, cards, installed):
    if installed:
        world.fetch()
    before = world.files()
    world.site.cards[family] = {"3": _some(family, 3), "0": {}, "half": _some(family, SIZES[family] // 2 - 20),
                                "wrong": {str(n + 5000): "?" for n in range(SIZES[family])}}[str(cards)]
    said = world.fails()
    assert said.startswith(f"{family}: ") and said.count(": ") == 1
    after = world.files()
    assert {name for name in after if name.startswith(family)} == {name for name in before if name.startswith(family)}
    assert all(after[name] == body for name, body in before.items())
    assert [one["family"] for one in world.service.waiting()] == ([family] if cards in (3, "half") else [])


@pytest.mark.parametrize("body", [b"[]", b'{"data": null}', b'{"data": [1, {"id": 2}]}', b"<html>", b""])
def test_an_answer_of_another_form_changes_nothing(world, body):
    world.fetch()
    before = world.files()
    world.site.broken = {"TCG": body, "Genesys": body}
    world.fails()
    assert world.files() == before


def test_a_new_tcg_list_without_its_date_is_reported_and_comes_by_itself_later(world):
    world.fetch()
    before = world.files()
    world.site.cards["TCG"]["1"], world.site.day = "Forbidden", None
    assert world.fails() == "TCG: there is a new list, but Konami's page has no date for it"
    assert world.files() == before
    world.site.day = "2027-01-15"
    assert world.fetch()["TCG"] == "2027-01-15" and world.service.waiting() == []
    assert set(world.files()) - set(before) == {"TCG_2027-01-15.json"}


def test_an_older_date_than_the_newest_list_is_not_believed(world):
    world.fetch()
    world.site.cards["TCG"]["1"], world.site.day = "Forbidden", "2026-02-02"
    assert "older than the one from 2026-11-01" in world.fails()
    one, = world.service.waiting()
    assert one["needs_date"] and one["newest"] == DAY
    before = world.files()
    for older in (None, "2026-10-31"):  # it would be saved without any effect
        with pytest.raises(bans.BanListRefused, match="2026-11-01 would still be the one that is used"):
            world.service.take_over(one["id"], older)
    assert world.files() == before
    undo = world.service.take_over(one["id"], "2026-12-01")
    assert world.service._newest("TCG")[1]["cards"]["1"] == "Forbidden"
    world.service.undo(undo)
    assert world.files() == before


def _cards(world, day):
    return json.loads((world.folder / f"TCG_{day}.json").read_text())["cards"]


def test_a_list_that_is_there_before_its_day_keeps_the_one_before_it(world, tmp_path, monkeypatch):
    """YGOPRODeck has the new list, Konami's page still the day of the old one."""
    from src.core.audit import audit

    world.fetch()
    before = world.files()
    world.site.cards["TCG"]["1"] = "Forbidden"
    world.fetch()
    early = world.service.changes()[0]
    entry = next(e for e in audit.iter_entries() if e["entity_id"] == f"TCG_{DAY}")
    assert "Limited" in json.dumps(entry["before"]) and "Forbidden" in json.dumps(entry["after"])  # both are in the history
    world.site.day = "2027-01-15"
    assert world.fetch()["TCG"] == "2027-01-15"
    assert _cards(world, DAY)["1"] == "Limited" and _cards(world, "2027-01-15")["1"] == "Forbidden"
    new, old = world.service.changes()[:2]
    assert (new["date"], new["changed"], old["id"], bool(old["undone"])) == ("2027-01-15", 1, early["id"], True)
    files = world.files()
    world.site.asked.clear()
    world.fetch()
    assert world.files() == files and "date" not in world.site.asked
    world.service.undo(new["id"])
    assert world.files() == before
    world.fetch()
    assert world.files() == before


@pytest.mark.parametrize("status, wait", [(429, timedelta(hours=2)), (503, timedelta(hours=2)), (403, timedelta(minutes=15)), (401, timedelta(minutes=15))])
def test_a_busy_or_refusing_site_is_not_asked_a_second_time(world, status, wait):
    world.site.status, world.site.headers = {"TCG": status}, {"Retry-After": "7200"}
    assert world.fails().startswith("YGOPRODeck: ")
    assert world.site.asked == ["TCG", "Genesys"]  # not OCG and Goat; the other site is not concerned
    assert world.service.retry_at - world.clock.now == wait
    world.fails()
    assert world.site.asked == ["TCG", "Genesys", "Genesys"]
    world.clock.now += wait
    world.site.status = {}
    world.fetch()
    assert len(world.files()) == 4


def test_konami_busy_at_the_date_is_an_error_and_is_not_asked_for_genesys(world):
    world.site.status = {"date": 503}
    said = world.fails()
    assert "Konami: busy" in said and "TCG: there is a new list" in said and world.site.asked == ["TCG", "date", "OCG", "Goat"]
    assert {name.split("_")[0] for name in world.files()} == {"OCG", "Goat"}


def test_requests_keep_the_distance_of_every_other_update(world):
    world.fetch()
    assert world.site.asked == ["TCG", "date", "OCG", "Goat", "Genesys"]
    # The clock of the test does not wait, so the second pause of YGOPRODeck comes on top of the first.
    assert [round(seconds) for seconds in (2 * world.waits[0], *world.waits[1:])] == [1, 1, 6]


def test_with_konami_switched_off_nothing_is_wrong_until_there_is_a_new_tcg_list(world):
    world.fetch()
    world.settings.update(sources={"konami": False})
    world.site.asked.clear()
    assert world.fetch()["TCG"] == DAY and not {"date", "Genesys"} & set(world.site.asked)
    world.site.cards["TCG"]["1"] = "Forbidden"
    assert "TCG: there is a new list, but Konami's page" in world.fails()


def test_a_refused_list_is_taken_over_by_hand_and_goes_back(world, monkeypatch):
    world.fetch()
    before = world.files()
    world.site.cards["TCG"] = _some("TCG", 120)
    world.fails()
    one, = world.service.waiting()
    assert (one["cards"], one["cards_before"], one["removed"], one["needs_date"]) == (120, 200, 80, False)
    undo = world.service.take_over(one["id"])
    assert world.service.waiting() == [] and len(json.loads(world.files()[f"TCG_{DAY}.json"])["cards"]) == 120
    world.fetch()  # the same list again is no error now
    world.service.undo(undo)
    assert world.files() == before
    with pytest.raises(LookupError):
        world.service.take_over(one["id"])


def test_a_refused_list_without_a_date_needs_one_only_if_its_source_has_dates(world, monkeypatch):
    _today(monkeypatch, "2026-12-22")
    world.site.cards.update(TCG=_some("TCG", 60), OCG=_some("OCG", 60))
    world.site.day = None
    world.fails()
    assert {one["family"]: one["needs_date"] for one in world.service.waiting()} == {"OCG": False, "TCG": True}
    for wrong in (None, "2026-02-31"):
        with pytest.raises(bans.BanListRefused, match="from when"):
            world.service.take_over("wait-TCG", wrong)
    world.service.take_over("wait-TCG", "2026-12-01")
    world.service.take_over("wait-OCG")
    assert {"TCG_2026-12-01.json", "OCG_2026-12-22.json"} <= set(world.files())


def test_undo_of_a_new_list_and_of_a_corrected_one(world, monkeypatch):
    _today(monkeypatch, "2026-12-22")
    world.fetch()
    before = world.files()
    world.site.cards["OCG"].pop("1")
    world.site.cards["OCG"].update({"500": "Forbidden", "2": "Forbidden"})
    world.site.cards["TCG"]["1"] = "Forbidden"
    _today(monkeypatch, "2026-12-29")
    world.fetch()
    ocg, tcg = world.service.changes()[:2]
    assert (ocg["family"], ocg["date"], ocg["is_seen"], ocg["added"], ocg["removed"], ocg["changed"]) == ("OCG", "2026-12-29", True, 1, 1, 1)
    assert (tcg["family"], tcg["date"], tcg["is_seen"], tcg["changed"]) == ("TCG", DAY, False, 1)
    assert {(line["card_id"], line["before"], line["after"]) for line in world.service.detail(ocg["id"])} == {
        (1, "Limited", None), (2, "Limited", "Forbidden"), (500, None, "Forbidden")}
    for change in (ocg, tcg):
        world.service.undo(change["id"])
        with pytest.raises(bans.AlreadyUndone):
            world.service.undo(change["id"])
    assert world.files() == before
    world.fetch()  # they do not return by themselves
    assert world.files() == before and [c["undone"] is not None for c in world.service.changes()[:2]] == [True, True]
    world.site.cards["OCG"]["501"] = "Limited"  # the next new list does
    assert world.fetch()["OCG"] == "2026-12-29"


def test_a_list_changed_since_stays(world):
    world.fetch()
    change = world.service.changes()[-1]
    asyncio.run(world.service.save_banlist("TCG", {"1": "Limited"}, DAY))
    before = world.files()
    with pytest.raises(bans.BanListRefused, match="changed since"):
        world.service.undo(change["id"])
    assert world.files() == before


@pytest.mark.parametrize("step", ["_write_json", "os.replace"])
def test_a_stop_while_writing_leaves_the_old_list_whole(world, monkeypatch, step):
    world.fetch()
    before = world.files()
    world.site.cards["TCG"]["1"] = "Forbidden"

    def stop(*args, **_):
        if step == "_write_json" or f"TCG_{DAY}.json" in str(args[-1]):
            raise KeyboardInterrupt
        return real(*args)

    real = bans.sources.os.replace
    with monkeypatch.context() as broken:
        broken.setattr(*((world.service, step) if step == "_write_json" else (sources.os, "replace")), stop)
        with pytest.raises(KeyboardInterrupt):
            world.fetch()
    assert {name: body for name, body in world.files().items() if not name.endswith(".part")} == before
    assert len(world.service.changes()) == 4  # noted, but it did not happen
    world.fetch()
    assert len(world.service.changes()) == 5
    world.service.undo(world.service.changes()[0]["id"])
    assert {name: body for name, body in world.files().items() if not name.endswith(".part")} == before


def test_a_damaged_list_is_not_replaced(world):
    world.fetch()
    path = world.folder / f"TCG_{DAY}.json"
    path.write_text('{"cards": {"1"')
    assert "damaged" in world.fails() and path.read_text() == '{"cards": {"1"'


def test_genesys_needs_a_card_database_that_knows_the_names(world, monkeypatch):
    monkeypatch.setattr(bans.ygo_service, "search_by_name", {f"Card {n}": SimpleNamespace(id=n) for n in range(1, 400)}.get)
    assert "201 of 600 names" in world.fails()


# over HTTP -------------------------------------------------------------------------


@pytest.fixture
def api(world, monkeypatch):
    from src.api import routes_updates
    from src.api.auth import get_principal
    from src.api.errors import install_error_handlers

    async def loaded(*_):
        return []

    told = []
    monkeypatch.setattr(routes_updates, "banlist_service", world.service)
    monkeypatch.setattr(routes_updates, "ygo_service", SimpleNamespace(
        load_card_database=loaded, get_card=lambda n: ApiCard(id=n, name=f"Card {n}", type="Spell Card", frameType="spell", desc="") if n < 300 else None))
    monkeypatch.setattr("src.services.updates.live.publish", lambda *news: told.append(news))
    app = FastAPI()  # a plain FastAPI process, without the interface
    install_error_handlers(app)
    app.dependency_overrides[get_principal] = lambda: SimpleNamespace(scope="admin")
    app.include_router(routes_updates.router)
    client = TestClient(app)
    client.told = told
    return client


def test_over_http(world, api):
    world.fetch()
    world.site.cards["TCG"].update({"1": "Forbidden", "400": "Limited"})
    world.site.cards["Goat"] = _some("Goat", 50)
    world.fails()
    shown = api.get("/api/v1/updates/ban-lists").json()
    assert shown["changes"][0]["family"] == "TCG" and shown["waiting"][0]["problem"] == "the new list has only 50 cards instead of 73"
    lines = api.get(f"/api/v1/updates/ban-lists/{shown['changes'][0]['id']}", params={"limit": 1}).json()
    assert lines == {"total": 2, "items": [{"card_id": 1, "name": "Card 1", "before": "Limited", "after": "Forbidden"}]}
    assert api.get("/api/v1/updates/ban-lists/wait-Goat").json()["total"] == 23
    taken = api.post("/api/v1/updates/ban-lists/wait-Goat/take-over", json={}).json()
    assert api.get("/api/v1/updates/ban-lists").json()["waiting"] == []
    assert api.post(f"/api/v1/updates/ban-lists/{taken['undo_id']}/undo").json() == {"id": taken["undo_id"]}
    again = api.post(f"/api/v1/updates/ban-lists/{taken['undo_id']}/undo")
    assert again.status_code == 409 and again.json()["code"] == "already_undone"
    assert api.post("/api/v1/updates/ban-lists/wait-Goat/take-over", json={}).status_code == 404
    assert api.told == [("changes", "changed", {"areas": ["updates"]})] * 2


@pytest.mark.parametrize("limits", [("Semi-Limited", "Forbidden"), ("Forbidden", "Limited", "Semi-Limited", "Forbidden"),
                                    ("Forbidden", "Limited", "Forbidden")])
def test_a_list_that_changed_twice_before_its_day_gives_the_old_day_its_first_cards(world, limits):
    world.fetch()
    before = world.files()
    for limit in limits:
        world.site.cards["TCG"]["1"] = limit
        world.fetch()
    world.site.day = "2027-01-15"
    world.fetch()
    assert _cards(world, DAY)["1"] == "Limited" and _cards(world, "2027-01-15")["1"] == "Forbidden"
    assert world.files()[f"TCG_{DAY}.json"] == before[f"TCG_{DAY}.json"]
    world.service.undo(world.service.changes()[0]["id"])
    assert world.files() == before


def test_a_list_that_was_taken_back_can_be_used_again(world):
    world.fetch()
    before = world.files()
    world.site.cards["TCG"]["1"] = "Forbidden"
    world.fetch()
    after, change = world.files(), world.service.changes()[0]
    with pytest.raises(LookupError):  # it is in use
        world.service.take_over(change["id"])
    world.service.undo(change["id"])
    again = world.service.take_over(change["id"])
    assert world.files() == after
    with pytest.raises(bans.BanListRefused, match="in use already"):
        world.service.take_over(change["id"])
    world.service.undo(again)
    assert world.files() == before
