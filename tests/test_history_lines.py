"""What happened to copies between two states, and what of the history is about cards. All cards are invented."""

import time

from src.core import audit_snapshots
from src.core.audit import AuditLog, audit
from src.services import catalog_repair, history_events, printing_correction, scan_into_opening
from src.services.history_events import CARDS_KEPT, HistoryEvents
from src.services.history_lines import joined, lines_between, lines_of_old
from src.services.sealed.openings import Assignment
from tests.api_coverage_helpers import client, env  # noqa: F401
from tests.ledger_helpers import card, collection_with, correct_catalog, line, tx, world  # noqa: F401
from tests.test_history_events import add, entry, newest, web, write  # noqa: F401


def stack(card=1, copies=1, place="Box", condition="Near Mint", language="EN", first=False, variant="v", **more):
    return {"card_id": card, "name": f"Card {card}", "variant_id": variant, "set_code": "DS-1", "rarity": "Rare", "image_id": None, "condition": condition,
            "language": language, "first_edition": first, "storage_location": place, "storage_position": None, "quantity": copies, **more}


def told(before, after, corrected=False):
    rows = [{str(at if row is None else tuple(row[key] for key in ("card_id", "variant_id", "condition", "language", "first_edition", "storage_location"))): row
             for at, row in enumerate(side)} for side in (before, after)]
    return [(line.kind, line.copies) for line in lines_between(*rows, corrected)]


def test_the_same_copies_are_found_again():
    assert told([], [stack(copies=2)]) == [("added", 2)]
    assert told([stack(copies=3)], [stack(copies=1)]) == [("removed", 2)]
    assert told([stack(copies=3)], [stack(copies=1), stack(copies=2, place="Binder")]) == [("moved", 2)]
    assert told([stack()], [stack(condition="Played")]) == [("changed", 1)]
    assert told([stack()], [stack(condition="Played", place="Binder")]) == [("changed", 1)]
    assert told([stack()], [stack(variant="w", set_code="DS-2")]) == [("added", 1), ("removed", 1)], "another printing is another copy"
    assert told([stack()], [stack(variant="w", set_code="DS-2")], True) == [("changed", 1)], "unless it was corrected"
    assert told([stack()], [stack(variant="w", place="Binder", condition="Played")]) == [("added", 1), ("removed", 1)]
    both = [stack(variant="w", set_code="DS-DE2", language="DE")]
    assert told([stack()], both, True) == told([stack(place="Binder")], both, True) == [("changed", 1)], "the language was corrected too"
    assert told([stack(1)], [stack(2)], True) == [("added", 1), ("removed", 1)], "another card stays another card"
    assert told([stack(1)], [stack(2)]) == [("added", 1), ("removed", 1)], "another card is no change"
    assert told([stack(copies=2, purchase_price=1)], [stack(copies=2, purchase_price=2)]) == []


def test_the_surest_pair_wins_and_the_rest_was_added_or_removed():
    before = [stack(copies=3), stack(copies=1, condition="Played")]
    after = [stack(copies=2, place="Binder"), stack(copies=2, condition="Good")]
    assert told(before, after) == [("moved", 2), ("changed", 1), ("changed", 1)]
    assert told([stack(copies=1)], [stack(copies=3, place="Binder")]) == [("added", 2), ("moved", 1)]


def test_the_window_has_everything_that_is_known_of_a_copy(web):
    add(web, (1, 2), storage_location="Box", condition="Played", language="DE", first_edition=True)
    detail = web("GET", f"/history/events/{newest(web)['id']}")
    (line,) = detail["lines"]
    assert {key: line[key] for key in ("kind", "copies", "name", "set_code", "rarity", "condition", "language", "first_edition", "storage", "before")} == {
        "kind": "added", "copies": 2, "name": "Blue-Eyes White Dragon", "set_code": "LOB-001", "rarity": "Ultra Rare", "condition": "Played", "language": "DE",
        "first_edition": True, "storage": "Box", "before": None}

    where = {"card_id": 1, "set_code": "LOB-001", "rarity": "Ultra Rare", "condition": "Played", "language": "DE", "first_edition": True, "storage_location": "Box"}
    web("POST", "/collections/Main.json/batch", {"operations": [{"op": "move", "quantity": 1, "to_storage": "Binder", "entry": where},
                                                               {"op": "add", "card_id": 2, "set_code": "SDY-006", "rarity": "Ultra Rare", "quantity": 1}]})
    event = newest(web)
    assert (event["added"], event["moved"], event["changed"]) == (1, 1, 0), "a move counts as one also beside something else"
    lines = web("GET", f"/history/events/{event['id']}")["lines"]
    assert [(line["kind"], line["copies"]) for line in lines] == [("added", 1), ("moved", 1)]
    assert (lines[1]["before"]["storage"], lines[1]["storage"]) == ("Box", "Binder")


def test_what_is_not_about_cards_is_counted_and_nothing_is_lost(web):
    def tell(what, action="update", **more):
        audit.record(what, "one", action, after={"a": 1}, summary=what, source="system", **more)

    add(web, (2, 1))
    web("POST", "/decks", {"name": "Tide", "main": [1], "extra": [], "side": []}, 201)
    tell("price")
    add(web, (1, 1))
    tell("settings")
    tell("price")
    tell("banlist")
    tell("catalog")
    ask = lambda **params: web("GET", "/history/events", **params)  # noqa: E731
    everything = ask(limit=200)
    assert everything["hidden"] == {"updates": 0, "decks": 0, "settings": 0, "other": 0} and everything["events"][0]["kind"] == "update"

    first = ask(view="cards", limit=1)
    assert [one["kind"] for one in first["events"]] == ["banlist"] and first["hidden"]["updates"] == 1
    second = ask(view="cards", limit=1, before=first["next"])
    assert [one["kind"] for one in second["events"]] == ["added"]
    assert second["hidden"] == {"updates": 1, "decks": 0, "settings": 1, "other": 0}, "only what lies between the pages"
    third = ask(view="cards", limit=1, before=second["next"])
    assert third["hidden"] == {"updates": 1, "decks": 1, "settings": 0, "other": 3} and third["next"] is None, "the rest is told with the last page"
    shown = [one for page in (first, second, third) for one in page["events"]]
    assert len(shown) + sum(sum(page["hidden"].values()) for page in (first, second, third)) == len(everything["events"])

    assert [one["kind"] for one in ask(view="cards", kind="decks")["events"]] == ["deck"], "a filter shows what it names"
    assert [one["kind"] for one in ask(kind="banlists")["events"]] == ["banlist"]
    assert [one["kind"] for one in ask(kind="updates")["events"]] == ["update", "banlist", "update", "update"]


def test_a_changed_copy_and_its_undo_are_about_cards_and_a_new_price_is_not(web):
    add(web, (1, 1))
    web("POST", "/collections/Main.json/batch", {"operations": [
        {"op": "remove", "quantity": 1, "entry": {"card_id": 1, "set_code": "LOB-001", "rarity": "Ultra Rare"}},
        {"op": "add", "card_id": 1, "set_code": "LOB-001", "rarity": "Ultra Rare", "condition": "Played", "quantity": 1}]})
    event = newest(web, view="cards")
    assert (event["kind"], event["added"], event["removed"], event["changed"]) == ("edited", 0, 0, 1)
    assert newest(web, kind="changed")["id"] == event["id"] and event["cards"][0]["changed"] == 1
    detail = web("GET", f"/history/events/{event['id']}")
    assert [(line["before"]["condition"], line["condition"]) for line in detail["lines"]] == [("Near Mint", "Played")]
    web("POST", "/undo", {"operation_id": detail["undo"]["operation_id"]})
    undo = newest(web, view="cards")
    assert (undo["kind"], undo["changed"]) == ("undo", 1)

    row = stack()
    audit.record("collection", "Main.json", "update", before={"cards": {"a": row}}, after={"cards": {"a": {**row, "market_value": 3}}})
    assert newest(web)["kind"] == "edited" and newest(web, view="cards")["id"] == undo["id"]


def test_a_corrected_printing_is_a_change_and_so_is_its_undo(web):
    assert history_events._CORRECTIONS == {printing_correction.NAME, catalog_repair.NAME, scan_into_opening.NAMES[1]}
    add(web, (1, 2))
    was, now = {"card_id": 1, "set_code": "LOB-001", "rarity": "Ultra Rare"}, {"set_code": "SDK-001", "rarity": "Ultra Rare", "not_in_catalog": True}
    send = lambda *operations: web("POST", "/collections/Main.json/batch", {"operations": operations})  # noqa: E731
    figures = lambda: [newest(web)[key] for key in ("added", "removed", "changed")]  # noqa: E731
    send({"op": "edit", "entry": was, "changes": {}, "printing": now})
    assert figures() == [0, 0, 2]
    detail = web("GET", f"/history/events/{newest(web)['id']}")
    assert [(line["before"]["set_code"], line["set_code"]) for line in detail["lines"]] == [("LOB-001", "SDK-001")]
    web("POST", "/undo", {"operation_id": detail["undo"]["operation_id"]})
    assert figures() == [0, 0, 2] and newest(web)["kind"] == "undo"
    assert [(line["kind"], line["set_code"]) for line in web("GET", f"/history/events/{newest(web)['id']}")["lines"]] == [("changed", "LOB-001")]

    send({"op": "remove", "quantity": 1, "entry": was}, {"op": "add", "card_id": 1, "quantity": 1, **now})
    assert figures() == [1, 1, 0], "one was taken out and another one put in"
    web("POST", "/undo", {"operation_id": web("GET", f"/history/events/{newest(web)['id']}")["undo"]["operation_id"]})
    assert figures() == [1, 1, 0]


def test_ban_lists_say_how_many_cards_changed(env):  # noqa: F811
    old, new = ({"date": day, "cards": {str(card): "Limited" for card in cards}} for day, cards in (("1", range(300)), ("2", range(1, 302))))
    audit_snapshots.record_document_change("banlist", "TCG", old, new, summary="Saved banlist TCG")
    audit_snapshots.record_document_change("banlist", "OCG", None, new, summary="Created banlist OCG")
    assert [event.ban_cards for event in history_events.history_events.page(kind="banlists").events] == [301, 3]


def test_old_lines_say_what_they_know(tmp_path):
    card = {"card_id": 7, "name": "Old Card", "set_code": "DS-7", "storage_location": "Binder", "condition": "Good"}
    lines = lines_of_old({"changes": [{"action": "ADD", "quantity": 1, "card_data": {"card_id": 7, "name": "Old Card"}},
                                      {"action": "UPDATE", "quantity": 2, "card_data": card, "old_data": {**card, "storage_location": None}},
                                      {"action": "UPDATE", "quantity": 1, "card_data": card, "old_data": {**card, "condition": "Played"}},
                                      {"action": "UPDATE", "quantity": 1, "card_data": card}, {"action": "ADD"}, None]})
    assert [(line.kind, line.copies, line.before is not None) for line in lines] == [("added", 1, False), ("moved", 2, True), ("changed", 1, True), ("changed", 1, False)]

    write(tmp_path, "2026-10", entry(1, "2026-10-01T10:00:00.000Z", source="legacy", entity_type="collection", entity_id="Main.json",
                                     after={"action": "REMOVE", "quantity": 3, "card_data": card}))
    events = HistoryEvents(AuditLog(str(tmp_path)))
    (event,) = events.page(only_cards=True).events
    assert [(line.kind, line.copies, line.row["set_code"]) for line in events.lines(event)] == [("removed", 3, "DS-7")]


def test_a_large_import_is_told_quickly_and_equal_lines_are_one(tmp_path):
    log = AuditLog(str(tmp_path))
    before = {f"b{n}": stack(n, 2) for n in range(5000)}
    after = {f"a{n}": stack(n, 3, place="Binder") for n in range(5000)}
    log.record("collection", "Main.json", "update", before={"cards": {}}, after={"cards": dict(list(after.items())[:200])},
               metadata={"stats": {"truncated": 4800}}, full_diff={"before": {"cards": before}, "after": {"cards": after}})
    events = HistoryEvents(log)
    event = events.page().events[0]
    assert (event.added, event.moved) == (5000, 10000)
    started = time.perf_counter()
    lines = events.lines(event)
    assert time.perf_counter() - started < 2 and len(lines) == 2 * CARDS_KEPT
    assert [(line.kind, line.copies) for line in joined(lines_between({}, {"a": stack(), "b": stack(copies=2)}), 5)] == [("added", 3)]


def test_a_corrected_card_was_not_bought_again(world):  # noqa: F811
    one = card(1)
    collection_with(world, {one: 2})
    world.ledger.record(tx("buy", line(f"{one.card_id}/{one.variant_id}", 2, "3.00"), counterparty="Example Card Shop"))
    correct_catalog(world, one, "TDE-DE001")
    event, bought = HistoryEvents(audit).page().events[:2]
    assert (event.kind, event.altered, event.deals) == ("edited", 2, []) and event.ledger_ids
    assert HistoryEvents(audit).page(kind="bought").events[0].id == bought.id


def test_a_corrected_scan_of_an_opened_product_is_a_change(world):  # noqa: F811
    collection_with(world, {})
    scanner = scan_into_opening.OpeningScanner(world.operations, world.openings)
    world.running_box()
    scanner.record(Assignment(card=card(1, first_edition=False, condition="Near Mint"), source_ref="s"), scan_into_opening.Place("main.json", None))
    scanner.correct("s", card(1, rarity="Rare", first_edition=False, condition="Near Mint"))
    event = HistoryEvents(audit).page().events[0]
    assert (event.added, event.removed, event.altered) == (0, 0, 1)
