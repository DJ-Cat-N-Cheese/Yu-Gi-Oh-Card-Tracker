"""The history as events: grouping, counting, filters, totals and undo from there. All cards are invented."""

import json
import os
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from src.api.errors import install_error_handlers
from src.core.audit import AuditLog, audit
from src.core.models import Deck
from src.services import operations
from src.api import routes_history
from src.services.history_events import CARDS_KEPT, HistoryEvents, history_events
from tests.api_coverage_helpers import client, env  # noqa: F401
from tests.ledger_helpers import card, line, tx, world  # noqa: F401

API = "/api/v1"


@pytest.fixture
def web(client, env, monkeypatch):  # noqa: F811
    install_error_handlers(client.app)
    monkeypatch.setattr(operations.operations, "store", env.pm)
    monkeypatch.setattr(operations.operations, "directory", str(env.tmp / "operations"))
    operations.operations._reset_log()

    def send(method, path, body=None, status=200, **params):
        answer = client.request(method, API + path, json=body, params=params or None)
        assert status is None or answer.status_code == status, answer.text
        return answer.json() if answer.content else None

    send("POST", "/collections", {"name": "Main"}, 201)
    for box in ("Box", "Binder"):
        send("POST", "/collections/Main.json/storage", {"name": box, "type": "Box"}, 201)
    return send


def add(web, *cards, collection="Main.json", **more):
    codes = {1: ("LOB-001", "Ultra Rare"), 2: ("SDY-006", "Ultra Rare")}
    web("POST", f"/collections/{collection}/batch", {"operations": [
        {"op": "add", "card_id": number, "set_code": codes[number][0], "rarity": codes[number][1], "quantity": copies, **more}
        for number, copies in cards]})


def newest(web, **params):
    return web("GET", "/history/events", **params)["events"][0]


def test_one_request_is_one_event_with_its_cards_and_its_undo(web):
    add(web, (1, 2), (2, 1), storage_location="Box")
    event = newest(web)
    assert (event["kind"], event["added"], event["removed"], event["card_count"]) == ("added", 3, 0, 2)
    assert [(c["name"], c["change"]) for c in event["cards"]] == [("Blue-Eyes White Dragon", 2), ("Dark Magician", 1)]
    assert event["storages"] == ["Box"] and event["collections"] == ["Main.json"] and not event["undone"]

    detail = web("GET", f"/history/events/{event['id']}")
    assert detail["undo"]["possible"], detail["undo"]
    web("POST", "/undo", {"operation_id": detail["undo"]["operation_id"]})
    events = web("GET", "/history/events")["events"]
    assert (events[0]["kind"], events[0]["removed"], events[0]["entries"]) == ("undo", 3, 2), "the undo and what it did are one event"
    assert events[1]["id"] == event["id"] and events[1]["undone"]
    assert "already" in web("GET", f"/history/events/{event['id']}")["undo"]["reason"]
    assert not web("GET", f"/history/events/{events[0]['id']}")["undo"]["possible"]


def test_moving_is_neither_adding_nor_removing(web):
    add(web, (1, 3), storage_location="Box")
    entry = {"card_id": 1, "set_code": "LOB-001", "rarity": "Ultra Rare", "storage_location": "Box"}
    web("POST", "/collections/Main.json/batch", {"operations": [{"op": "move", "quantity": 2, "to_storage": "Binder", "entry": entry}]})
    event = newest(web)
    assert (event["kind"], event["moved"], event["added"], event["removed"]) == ("moved", 2, 0, 0)
    assert event["storages"] == ["Binder"] and event["cards"][0]["change"] == 0 and event["cards"][0]["copies"] == 2


def test_filters_collections_and_pages(web, env):  # noqa: F811
    web("POST", "/collections", {"name": "Other"}, 201)
    for _ in range(5):
        add(web, (1, 1))
    add(web, (2, 1), collection="Other.json")
    web("POST", "/decks", {"name": "Tide", "main": [1, 2], "extra": [], "side": []}, 201)
    audit.record("price", "daily", "update", after={"prices": 3}, summary="Collected 3 prices", source="system")

    kinds = lambda **params: [e["kind"] for e in web("GET", "/history/events", **params)["events"]]  # noqa: E731
    assert kinds(kind="decks") == ["deck"] and kinds(kind="updates") == ["update"] and kinds(kind="sold") == []
    assert kinds(kind="added") == ["added"] * 6
    assert kinds(kind="added", collection="Main.json") == ["added"] * 5
    assert kinds(collection="Main.json")[:2] == ["update", "deck"], "what concerns no collection stays"

    seen, before = [], None
    while True:
        page = web("GET", "/history/events", limit=2, kind="added", **({"before": before} if before else {}))
        seen += [event["id"] for event in page["events"]]
        add(web, (2, 1))  # something new does not shift the pages
        before = page["next"]
        if before is None:
            break
    assert len(seen) == len(set(seen)) == 6
    web("GET", "/history/events", before="gone", status=404)
    web("GET", "/history/events/gone", status=404)


def test_a_deleted_deck_comes_back_from_its_event(web):
    web("POST", "/decks", {"name": "Tide", "main": [1, 2], "extra": [], "side": []}, 201)
    web("DELETE", "/decks/Tide.ydk")
    event = newest(web, kind="decks")
    undo = web("GET", f"/history/events/{event['id']}")["undo"]
    assert undo["possible"] and undo["operation_id"]
    web("POST", "/undo", {"operation_id": undo["operation_id"]})
    assert web("GET", "/decks/Tide.ydk")["main"] == [1, 2]
    assert web("GET", f"/history/events/{event['id']}")["undone"]


def test_a_deck_brought_back_by_its_message_is_undone_in_the_history(web, env):  # noqa: F811
    for with_record in (True, False):
        web("POST", "/decks", {"name": "Tide", "main": [1, 2], "extra": [], "side": []}, 201)
        answer = web("DELETE", "/decks/Tide.ydk")
        event = newest(web, kind="decks")
        if not with_record:  # deleted before there were records
            os.remove(os.path.join(env.pm.decks_dir, ".undo", f"{answer['undo_id']}.json"))
            assert web("GET", f"/history/events/{event['id']}")["undo"]["decks"] == answer["undo"]
        web("POST", "/decks/restore", {"undo": answer["undo"]})
        detail = web("GET", f"/history/events/{event['id']}")
        assert detail["undone"] and not detail["undo"]["possible"] and "already" in detail["undo"]["reason"]
        web("DELETE", "/decks/Tide.ydk")


def grouped(web, *requests):
    """Several requests of one program under one id."""
    with patch("src.core.audit.new_correlation_id", return_value="one-run"):
        for path, body in requests:
            web("POST", path, body)


ADD = {"op": "add", "card_id": 1, "set_code": "LOB-001", "rarity": "Ultra Rare", "quantity": 2}


def test_an_event_of_two_collections_is_not_undone_by_half(web):
    web("POST", "/collections", {"name": "Other"}, 201)
    grouped(web, *((f"/collections/{file}/batch", {"operations": [ADD]}) for file in ("Main.json", "Other.json")))
    event = newest(web)
    detail = web("GET", f"/history/events/{event['id']}")
    assert detail["added"] == 4 and not detail["undo"]["possible"]
    assert detail["undo"]["reason"] == "These are 2 changes in Main and Other that were made one after the other. They cannot be undone together."
    web("POST", "/undo", {"scope": "collection:Main.json"})
    rest = web("GET", f"/history/events/{event['id']}")
    assert not rest["undone"] and rest["undo"]["possible"], "one half is left, and Undo takes exactly that back"
    web("POST", "/undo", {"operation_id": rest["undo"]["operation_id"]})
    assert web("GET", f"/history/events/{event['id']}")["undone"]


def test_three_requests_of_one_program_say_why_they_cannot_be_undone(web):
    grouped(web, *[("/collections/Main.json/batch", {"operations": [ADD]})] * 3)
    event = newest(web)
    assert web("GET", f"/history/events/{event['id']}")["undo"]["reason"] == "These are 3 changes that were made one after the other. They cannot be undone together."
    for left in (True, True, False):
        web("POST", "/undo", {"scope": "collection:Main.json"})
        assert web("GET", f"/history/events/{event['id']}")["undone"] is not left


def test_events_follow_a_renamed_collection(web):
    add(web, (1, 2))
    event = newest(web)
    web("POST", "/collections/Main.json/rename", {"new_name": "Binder one.json"})
    file = web("GET", "/history/events", kind="added")["events"][0]["collections"][0]
    assert file != "Main.json" and newest(web, kind="added", collection=file)["id"] == event["id"]
    assert web("GET", "/history/totals", start=["2020-01-01T00:00:00Z"], collection=file)[0]["added"] == 2
    web("POST", "/undo", {"operation_id": web("GET", f"/history/events/{event['id']}")["undo"]["operation_id"]})
    web("POST", "/collections", {"name": "Main"}, 201)
    assert web("GET", "/history/totals", start=["2020-01-01T00:00:00Z"], collection="Main.json")[0]["added"] == 0


def test_every_event_that_cannot_be_undone_says_why(web):
    add(web, (1, 2), storage_location="Box")
    web("DELETE", "/collections/Main.json/storage/Box")
    gone = newest(web)
    assert gone["storage_gone"] == "Box"
    web("PATCH", "/collections/Main.json", {"description": "Mine"}, None)
    web("PATCH", "/preferences", {"collection": "Main.json"}, None)
    for event in web("GET", "/history/events")["events"]:
        undo = web("GET", f"/history/events/{event['id']}")["undo"]
        assert undo["possible"] or undo["reason"], event["summary"]


def test_totals_per_week(web):
    add(web, (1, 4))
    web("POST", "/collections/Main.json/batch", {"operations": [
        {"op": "remove", "quantity": 1, "entry": {"card_id": 1, "set_code": "LOB-001", "rarity": "Ultra Rare"}}]})
    now = datetime.now(timezone.utc)
    starts = [(now - timedelta(days=days)).isoformat() for days in (14, 7)] + [(now + timedelta(hours=1)).isoformat()]
    assert [(t["added"], t["removed"]) for t in web("GET", "/history/totals", start=starts, collection="Main.json")] == [(0, 0), (4, 1), (0, 0)]
    assert [t["added"] for t in web("GET", "/history/totals", start=starts, collection="Other.json")] == [0, 0, 0]
    web("GET", "/history/totals", start=list(reversed(starts)), status=422)
    web("GET", "/history/totals", start=["2026-12-01T00:00:00"], status=422)


def test_purchases_sales_and_openings(world, monkeypatch):  # noqa: F811
    events = HistoryEvents(audit)
    buy = world.ledger.record(tx("buy", line("a", 2, "10.00"), counterparty="Example Card Shop", extras=[{"kind": "shipping", "amount": "1.50"}]))
    event = events.page()[0][0]
    assert (event.kind, event.deals) == ("bought", [{"with": "Example Card Shop", "currency": "EUR", "copies": 2, "total": 1150}])
    world.ledger.record(tx("sell", line("a", 1, "9.00"), platform="Cardmarket", extras=[{"kind": "fee", "amount": "0.45"}]))
    assert events.page()[0][0].kind == "sold" and events.page()[0][0].deals[0]["total"] == 855, "without what the sale cost"
    product = world.product()
    world.stock(product)
    world.start(product)
    assert events.page()[0][0].kind == "opened" and events.page()[0][0].product == "Test Defenders Box"
    world.assign(card(1))
    assert events.page(kind="opened")[0][0].product == "Test Defenders Box"
    before = [event.id for event in events.page()[0]]
    kept, _ = world.openings.hold("not decided")
    assert [event.id for event in events.page()[0]] == before, "a place kept for a card to be decided is no step of its own"
    assert audit.query(entity_type="opening", limit=1)["items"][0]["metadata"]["operation_id"] == kept.operation_id, "the log has it"
    world.openings.drop_holds(["not decided"])
    assert [event.id for event in events.page()[0]] == before
    world.assign(card(2))
    world.ledger.undo()
    assert [event.kind for event in events.page()[0][:2]] == ["undo", "opened"] and events.page()[0][1].undone
    assert events.get(events.page(kind="bought")[0][-1].id).ledger_ids[-1] == buy.operation_id


def entry(number, at, correlation=None, **more):
    return {"schema_version": 1, "id": f"{number:013x}-x", "timestamp": at, "actor": {"kind": "user", "name": "admin", "key_id": None},
            "source": "ui", "via": "ui", "entity_type": "deck", "entity_id": f"main/{number}.ydk", "action": "update", "summary": f"Deck {number}",
            "correlation_id": correlation, "before": None, "after": None, **more}


def write(folder, month, *entries, mode="a"):
    os.makedirs(folder, exist_ok=True)
    with open(folder / f"{month}.jsonl", mode, encoding="utf-8") as handle:
        handle.writelines(json.dumps(one) + "\n" for one in entries)


def test_only_what_is_new_is_read_and_a_changed_log_is_read_again(tmp_path, monkeypatch):
    folder = tmp_path / "log"
    events = HistoryEvents(AuditLog(str(folder)))
    assert events.page() == ([], False, {})
    write(folder, "2026-11", entry(1, "2026-11-01T10:00:00.000Z", "a"), entry(2, "2026-11-01T10:00:05.000Z", "a"))
    write(folder, "2026-12", entry(3, "2026-12-01T10:00:00.000Z"))
    assert [(e.id[-1], e.entries) for e in events.page()[0]] == [("x", 1), ("a", 2)]

    with open(folder / "2026-12.jsonl", "a", encoding="utf-8") as handle:
        handle.write('{"half')
    assert len(events.page()[0]) == 2
    with open(folder / "2026-12.jsonl", "a", encoding="utf-8") as handle:
        handle.write(' a line"\n[]\n')
    write(folder, "2026-10", entry(4, "2026-10-01T10:00:00.000Z", source="legacy", correlation_id="file"),
          entry(5, "2026-10-01T09:00:00.000Z", source="legacy", correlation_id="file"))
    assert [e.summaries[0] for e in events.page()[0]] == ["Deck 3", "Deck 1", "Deck 4", "Deck 5"], "old lines stand at their time, each by itself"

    replaced = folder / "new"
    replaced.write_text(json.dumps(entry(9, "2026-12-02T10:00:00.000Z")) + "\n")
    os.replace(replaced, folder / "2026-12.jsonl")
    assert [e.summaries[0] for e in events.page()[0]] == ["Deck 9", "Deck 1", "Deck 4", "Deck 5"]
    os.remove(folder / "2026-10.jsonl")
    assert len(events.page()[0]) == 2


def test_old_changelogs_and_big_changes_are_counted(tmp_path):
    folder = tmp_path / "log"
    data = {"card_id": 7, "name": "Old Card", "image_id": None}
    legacy = {"source": "legacy", "entity_type": "collection", "entity_id": "Main.json"}
    write(folder, "2026-10", entry(1, "2026-10-01T10:00:00.000Z", after={"action": "ADD", "quantity": 3, "card_data": data}, **legacy),
          entry(2, "2026-10-01T11:00:00.000Z", after={"changes": [{"action": "REMOVE", "quantity": 1, "card_data": data},
                                                                 {"action": "UPDATE", "quantity": 2, "card_data": data}]}, **legacy))
    log = AuditLog(str(folder))
    events = HistoryEvents(log)
    assert [(e.added, e.removed, e.kind) for e in events.page()[0]] == [(0, 1, "removed"), (3, 0, "added")]

    rows = {str(n): {"card_id": n, "name": f"Card {n}", "variant_id": str(n), "image_id": None, "quantity": 2} for n in range(CARDS_KEPT + 100)}
    log.record("collection", "Main.json", "update", before={"cards": {}}, after={"cards": dict(list(rows.items())[:200])},
               metadata={"stats": {"truncated": 400}}, full_diff={"before": {"cards": {}}, "after": {"cards": rows}})
    event = events.page()[0][0]
    assert event.added == 2 * len(rows) and len(event.cards) == CARDS_KEPT and event.more_cards == 100


def test_100_000_entries_answer_in_200_ms(tmp_path):
    folder, at, months = tmp_path / "log", datetime(2026, 3, 1, tzinfo=timezone.utc), {}
    for number in range(100_000):
        at += timedelta(minutes=4)
        row = {"card_id": number % 5000, "name": "Card", "variant_id": "v", "image_id": None, "quantity": 1}
        months.setdefault(at.strftime("%Y-%m"), []).append(entry(
            number, at.isoformat(timespec="milliseconds").replace("+00:00", "Z"), f"c{number // 2}", entity_type="collection",
            entity_id="Main.json", before={"cards": {}}, after={"cards": {"a": row}}))
    for month, entries in months.items():
        write(folder, month, *entries)
    events = HistoryEvents(AuditLog(str(folder)))
    events.get("")  # what the app does when it starts
    for question in (events.page, lambda: events.page(kind="sold"), lambda: events.page(collection="Other.json"),
                     lambda: events.totals(["2026-01-01T00:00:00.000Z"])):
        took = []
        for _ in range(3):
            start = time.perf_counter()
            question()
            took.append(time.perf_counter() - start)
        assert min(took) < .2, took
    assert events.totals(["2026-01-01T00:00:00.000Z"]) == [(100_000, 0)]


def test_the_log_is_read_when_the_app_starts(env):  # noqa: F811
    env.pm.save_deck(Deck(name="A", main=[1], extra=[], side=[]), "A.ydk")
    history_events.warm()
    assert history_events.page()[0]


def test_a_deck_shows_its_cover_cards_also_when_it_is_gone(web):
    web("POST", "/decks", {"name": "Tide", "folder": "main", "main": [1, 2, 2, 2], "extra": [], "side": []}, 201)
    web("PATCH", "/decks/Tide.ydk/metadata", {"notes": "mine"}, folder="main")
    web("POST", "/decks/Tide.ydk/rename", {"new_name": "Wave"}, folder="main")
    web("PATCH", "/decks/Wave.ydk/metadata", {"cover_card_id": 1}, folder="main")
    web("DELETE", "/decks/Wave.ydk", folder="main", status=None)
    events = web("GET", "/history/events", kind="decks")["events"]
    assert [(event["summary"].split(" ")[0], event["decks"]) for event in events] == [
        ("Deleted", ["main/Wave.ydk"]), ("Updated", ["main/Wave.ydk"]), ("Renamed", ["main/Wave.ydk"]),
        ("Updated", ["main/Tide.ydk"]), ("Created", ["main/Tide.ydk"])]
    assert [event["deck_pictures"][0]["pictures"] for event in events] == [[2, 1]] * 5
    assert web("GET", f"/history/events/{events[0]['id']}")["deck_pictures"] == events[0]["deck_pictures"]


def test_decks_keep_their_cards_when_their_folder_gets_another_name(web):
    web("POST", "/deck-folders", {"path": "Store"}, 201)
    web("POST", "/decks", {"name": "Tide", "folder": "Store", "main": [1], "extra": [], "side": []}, 201)
    web("PATCH", "/decks/Tide.ydk/metadata", {"notes": "mine"}, folder="Store")
    web("POST", "/deck-folders/rename", {"path": "Store", "new_path": "Shop"})
    event = newest(web)
    assert (event["folders"], event["decks"]) == (["Shop"], ["Shop/Tide.ydk"]) and event["summary"].startswith("Renamed deck folder Store to Shop")
    web("PATCH", "/decks/Tide.ydk/metadata", {"notes": "ours"}, folder="Shop")
    assert newest(web)["deck_pictures"] == [{"deck": "Shop/Tide.ydk", "pictures": [1]}]


def test_a_new_folder_with_its_style_is_one_event_in_plain_words(web):
    web("POST", "/deck-folders", {"path": "Store", "color": "#5e86dc"}, 201)
    event = newest(web)
    assert (event["folders"], event["entries"]) == (["Store"], 2) and event["summary"].startswith("Created deck folder Store")
    web("DELETE", "/deck-folders?path=Store")
    assert newest(web)["summary"] == "Deleted deck folder Store, its decks moved to the main folder"


@pytest.mark.parametrize("types, place", [(("catalog_overlay", "card"), "Card catalog"), (("card",), "Updates of cards"),
                                          (("catalog_overlay", "catalog"), "Updates of cards"), (("price",), "Updates of cards")])
def test_a_change_of_a_card_by_hand_names_the_card_catalog(tmp_path, types, place):
    write(tmp_path, "2026-12", *(entry(number, "2026-12-01T10:00:00.000Z", "a", entity_type=kind, entity_id=kind)
                                 for number, kind in enumerate(types, 1)))
    event = HistoryEvents(AuditLog(str(tmp_path))).page()[0][0]
    assert place in routes_history._why_not(event)


def test_a_new_change_of_collections_is_not_called_too_old(web):
    add(web, (1, 2))
    reason = lambda: web("GET", f"/history/events/{newest(web)['id']}")["undo"]["reason"]
    web("POST", "/collections", {"name": "Two"}, 201)
    add(web, (2, 1), collection="Two.json")
    web("POST", "/collections/merge", {"first": "Main.json", "second": "Two.json", "name": "Both"}, 201)
    assert reason() == "New, renamed and deleted collections cannot be undone from here."
    web("DELETE", "/collections/Two.json")
    assert reason() == ("New, renamed and deleted collections cannot be undone from here. "
                        "A deleted one is brought back with Deleted collections.")
