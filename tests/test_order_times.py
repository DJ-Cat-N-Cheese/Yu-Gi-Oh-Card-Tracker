"""When an order was placed, paid, sent and arrived: read once, added to by a later copy, never guessed. All data is invented."""

import os

import pytest

from src.services import order_times
from src.services.import_drafts.service import DraftChange, OptionsInput, RowChange
from src.services.ledger.model import Transaction
from src.services.ledger.service import ConflictError
from src.services.order_times import Moments, days_in_transit, days_until_sent, news
from tests.ledger_helpers import world  # noqa: F401
from tests.test_cardmarket_text import PURCHASE
from tests.test_import_drafts import api, imports, make_pdf, read  # noqa: F401
from tests.test_old_orders import service  # noqa: F401

# With cards that the small catalog of these tests knows.
ARRIVED = PURCHASE[:PURCHASE.index("2 Test Dragon")] + "2 Test Dragon 001 EN NM TDE UR First Edition - fast delivery 3,00 EUR\n" \
    "4 Lonely Knight 004 EN EX TLK R 1,05 EUR\n"
ARRIVED = ARRIVED.replace("12,15", "10,20").replace("13,80", "11,85")
SENT = ARRIVED.replace("Arrived 09.11.2026 12:10", "Sent 06.11.2026 17:30").replace("Arrived: 09.11.2026 12:10", "Not yet arrived")
PAID = SENT.replace("Sent 06.11.2026 17:30", "Paid 04.11.2026 09:15").replace("Sent: 06.11.2026 17:30", "Not yet sent").replace(
    "Tracking Code LX000000000DE\n", "")
ALL = {"ordered": "2026-11-03T14:02", "paid": "2026-11-04T09:15", "sent": "2026-11-06T17:30", "arrived": "2026-11-09T12:10",
       "tracking": "LX000000000DE"}


def save(service, view):
    return service.commit(view.draft.id, revision=view.draft.revision, base=view.plan.base)[1]


def moments(service, entry_id):
    return service._entries().get(entry_id).moments


def test_the_four_dates_of_a_pdf_are_kept_with_the_order(imports):  # noqa: F811
    view = read(imports, make_pdf(ARRIVED.splitlines()), "order.pdf")
    assert view.draft.order.moments.model_dump() == ALL and view.draft.order.date == "2026-11-04"
    entry = imports._entries().get(save(imports, view).result["transaction_id"])
    assert entry.moments.model_dump() == ALL and entry.received_on == "2026-11-09"
    assert (days_until_sent(entry.moments), days_in_transit(entry.moments)) == (2, 3)


def test_no_name_and_no_address_is_kept_anywhere(imports):  # noqa: F811
    save(imports, read(imports, make_pdf(ARRIVED.splitlines()), "order.pdf"))
    root = os.path.dirname(imports.directory)
    everything = b"".join(open(os.path.join(folder, name), "rb").read() for folder, _, names in os.walk(root) for name in names)
    assert b"Turmspringer-Karten" in everything
    for private in (b"Erika", b"Musterweg", b"Mustermann", b"sammler00", b"%PDF"):
        assert private not in everything


def test_a_recorded_order_needs_no_collection(imports):  # noqa: F811
    first = save(imports, read(imports, SENT, collection="main.json")).result["transaction_id"]
    view = read(imports, ARRIVED, collection=None, record_purchase=True)
    assert view.draft.options.collection is None
    assert view.plan.duplicate_of == first and "already recorded" in view.plan.block_reason
    assert view.plan.new_dates == {"arrived": ALL["arrived"]}


def test_the_same_order_uploaded_again_only_adds_the_new_dates(imports):  # noqa: F811
    main = os.path.join(imports.store.data_dir, "main.json")
    first = save(imports, read(imports, make_pdf(PAID.splitlines()), "order.pdf")).result["transaction_id"]
    before, cards = imports.ledger.get(first), open(main).read()
    assert moments(imports, first).model_dump() == {**ALL, "sent": None, "arrived": None, "tracking": None}

    view = read(imports, make_pdf(SENT.splitlines()), "order.pdf")
    assert view.plan.duplicate_of == first and "already recorded" in view.plan.block_reason
    assert view.plan.new_dates == {"sent": ALL["sent"], "tracking": ALL["tracking"]}
    with pytest.raises(ConflictError):
        save(imports, view)
    view, done = imports.add_dates(view.draft.id, revision=view.draft.revision, base=view.plan.base, request_id="d-1")
    assert (view.draft.state, view.draft.dated) == ("committed", first)

    view = read(imports, ARRIVED)
    assert view.plan.new_dates == {"arrived": ALL["arrived"]}
    _, last = imports.add_dates(view.draft.id, revision=view.draft.revision, base=view.plan.base)
    assert moments(imports, first).model_dump() == ALL
    assert imports.ledger.get(first) == before and open(main).read() == cards
    assert len(imports.ledger.records("tx", type(before))) == 1

    again = read(imports, ARRIVED + "\n")
    assert again.plan.duplicate_of == first and again.plan.new_dates == {}
    with pytest.raises(ConflictError, match="nothing new"):
        imports.add_dates(again.draft.id, revision=again.draft.revision, base=again.plan.base)

    imports.operations.undo(last.operation_id)
    assert moments(imports, first).arrived is None and imports.get(view.draft.id).draft.state == "ready"
    assert imports.get(view.draft.id).plan.new_dates == {"arrived": ALL["arrived"]}


def test_what_was_shown_must_still_be_so(imports):  # noqa: F811
    save(imports, read(imports, PAID))
    view, other = read(imports, ARRIVED), read(imports, SENT)
    imports.add_dates(other.draft.id, revision=other.draft.revision, base=other.plan.base)
    with pytest.raises(ConflictError, match="changed meanwhile"):
        imports.add_dates(view.draft.id, revision=view.draft.revision, base=view.plan.base)


def test_an_order_saved_without_its_number_is_found_again(imports):  # noqa: F811
    """The older reader knew neither "Purchase #" nor "Seller - Name", and took the day of the payment."""
    view = read(imports, ARRIVED.replace("Purchase #1900000001\n", ""))
    old = save(imports, view).result["transaction_id"]
    imports.ledger.run("test", lambda draft: draft.remove("order_times", old) or {}, summary="")
    assert moments(imports, old).model_dump() == dict.fromkeys(ALL)  # nobody knows which day that was
    found = read(imports, ARRIVED).plan
    assert found.duplicate_of == old and found.new_dates == {**ALL, "reference": "1900000001"}
    cards, view = imports.store.load_collection("main.json"), read(imports, ARRIVED)
    done = imports.add_dates(view.draft.id, revision=view.draft.revision, base=view.plan.base)[1]
    entry = imports._entries().get(old)
    assert entry.transaction.reference == "1900000001" and moments(imports, old).model_dump() == ALL
    assert imports.store.load_collection("main.json").model_dump() == cards.model_dump() and len([t for t in imports.ledger.records("tx", Transaction).values() if t.type == "buy"]) == 1
    assert read(imports, ARRIVED).plan.new_dates == {}  # from now on the number says it
    imports.operations.undo(done.operation_id)
    assert imports._entries().get(old).transaction.reference is None
    for other in (ARRIVED.replace("2 Test Dragon", "1 Test Dragon"), ARRIVED.replace("Turmspringer-Karten", "Somebody Else"),
                  ARRIVED.replace("03.11.2026 14:02", "01.11.2026 14:02").replace("04.11.2026 09:15", "05.11.2026 09:15")):
        assert read(imports, other).plan.duplicate_of is None


def test_an_order_saved_without_its_number_and_an_unread_line_is_asked_about(imports):  # noqa: F811
    """The older reader left one line of some orders open, so neither copies nor sum are the same."""
    whole = read(imports, ARRIVED)
    cards = [p.row for p in whole.plan.rows if p.row.kind == "card"]
    assert len(whole.plan.rows) >= 2
    short = read(imports, "\n".join(line for line in ARRIVED.replace("Purchase #1900000001\n", "").splitlines() if line.strip() != cards[-1].source_text.strip()))
    assert len(short.plan.rows) == len(whole.plan.rows) - 1
    old = save(imports, short).result["transaction_id"]
    plan = read(imports, ARRIVED).plan
    assert plan.duplicate_of == old and plan.duplicate_day and plan.new_dates["reference"] == "1900000001" and "already recorded" in plan.block_reason
    draft = read(imports, ARRIVED).draft
    assert imports.change(draft.id, DraftChange(options=OptionsInput(again=True))).plan.duplicate_of is None  # it is another order


def test_a_line_entered_by_hand_without_its_price_does_not_hide_the_order(imports):  # noqa: F811
    view = read(imports, ARRIVED.replace("Purchase #1900000001\n", ""))
    last = view.plan.rows[-1].row
    imports.change_rows(view.draft.id, RowChange(not_sent=1, refunded="1.50"), row_ids=[view.plan.rows[0].row.id])
    old = save(imports, imports.change_rows(view.draft.id, RowChange(quantity=1, unit_amount=None), row_ids=[last.id])).result["transaction_id"]

    def saved():
        entries = imports.ledger.records("tx", Transaction)
        return {key: entry.model_dump(exclude={"reference", "revision", "updated_at"}) for key, entry in entries.items()}, imports.store.load_collection("main.json").model_dump()

    before, view = saved(), read(imports, ARRIVED)
    assert len(before[0]) == 2  # the order and its refund
    assert view.plan.duplicate_of == old and view.plan.new_dates["reference"] == "1900000001"
    imports.add_dates(view.draft.id, revision=view.draft.revision, base=view.plan.base)
    assert imports.ledger.get(old).reference == "1900000001" and saved() == before


def test_a_day_corrected_at_the_order_counts_from_then_on(imports, service, api):  # noqa: F811
    entry = save(imports, read(imports, ARRIVED)).result["transaction_id"]
    shown = api("GET", f"/money/entries/{entry}", scope="read").json()
    assert shown["moments"] == {**ALL, "days_until_sent": 2, "days_in_transit": 3} and shown["received_on"] == "2026-11-09"
    book = imports.ledger.get(entry)
    body = {"type": "buy", "date": "2026-11-04", "platform": book.platform, "reference": book.reference,
            "lines": [{"id": line.id, "item": line.item.model_dump(), "quantity": line.quantity, "amount": None} for line in book.lines],
            "received_on": "2026-11-10", "extras": shown["extras"]}
    done = api("PUT", f"/money/entries/{entry}", body, revision=shown["revision"])
    assert done.status_code == 200, done.text
    now = api("GET", f"/money/entries/{entry}", scope="read").json()
    assert now["moments"] == {**ALL, "arrived": "2026-11-10", "days_until_sent": 2, "days_in_transit": 4}
    del body["received_on"]
    done = api("PUT", f"/money/entries/{entry}", {**body, "moments": {**ALL, "sent": None}}, revision=now["revision"])
    assert done.status_code == 200, done.text
    now = api("GET", f"/money/entries/{entry}", scope="read").json()["moments"]
    assert now == {**ALL, "sent": None, "days_until_sent": None, "days_in_transit": None}


def test_unknown_stays_unknown():
    assert days_until_sent(Moments(sent="2026-11-06")) is None and days_in_transit(Moments(sent="2026-11-06")) is None
    assert days_in_transit(Moments(sent="2026-11-06", arrived="2026-11-05")) is None  # the wrong way round
    assert days_until_sent(Moments(ordered="2026-11-03T23:59", sent="2026-11-04T00:01")) == 1
    assert news(Moments(paid="2026-11-04"), Moments(paid="2026-11-05", ordered="2026-11-04")) == {"ordered": "2026-11-04"}
    assert news(Moments(paid="2026-11-04"), Moments(paid="2026-11-04T09:15")) == {"paid": "2026-11-04T09:15"}
    with pytest.raises(ValueError):
        order_times.check_moment("04.11.2026")


def test_whether_the_parcel_has_arrived_is_preselected(imports):  # noqa: F811
    from tests.test_import_drafts import ORDER

    assert [read(imports, text).draft.options.arrived for text in (ARRIVED, SENT, PAID, ORDER)] == [True, False, False, True]
    assert read(imports, SENT, arrived=True).draft.options.arrived  # said by a person
    entry = save(imports, read(imports, SENT)).result["transaction_id"]
    assert sum(line.expected for line in imports._entries().get(entry).lines) == 6


def copies_in(imports):  # noqa: F811
    return {(card.card_id, entry.storage_location, entry.quantity, round(entry.purchase_price or 0, 4), entry.purchase_date)
            for card in imports.store.load_collection("main.json").cards for variant in card.variants for entry in variant.entries}


def test_the_cards_of_a_parcel_wait_and_go_where_the_import_said(imports, service, api):  # noqa: F811
    def count():
        return sum(quantity for _, _, quantity, *_ in copies_in(imports))

    before, there = copies_in(imports), count()
    view = read(imports, SENT, collection="main.json", default_storage="Box")
    entry = save(imports, view).result["transaction_id"]
    assert copies_in(imports) == before  # they are on their way
    shown = api("GET", f"/money/entries/{entry}", scope="read").json()
    assert shown["goes_into"] == "main.json" and shown["on_the_way"] == 6 and shown["received_on"] is None
    dragon, knight = shown["line_list"]
    body = {"received_on": "2026-11-09", "lines": {knight["id"]: 3}, "collection": "main.json"}
    part = api("POST", f"/money/entries/{entry}/arrived", body, key="a-1", revision=shown["revision"])
    assert part.status_code == 200, part.text
    assert api("POST", f"/money/entries/{entry}/arrived", body, key="a-1", revision=shown["revision"]).json()["replayed"]
    assert copies_in(imports) - before == {(1004, "Box", 3, 1.05, "2026-11-04")}
    now = part.json()["entry"]
    assert now["on_the_way"] == 3 and now["goes_into"] == "main.json" and now["received_on"] is None
    last = api("POST", f"/money/entries/{entry}/arrived", {**body, "lines": None}, revision=now["revision"]).json()
    assert last["entry"]["on_the_way"] == 0 and last["entry"]["goes_into"] is None and last["entry"]["moments"]["arrived"] == "2026-11-09"
    assert (1004, "Box", 4, 1.05, "2026-11-04") in copies_in(imports) and count() == there + 6
    undone = api("POST", "/undo", {"operation_id": last["operation_id"]})
    assert undone.status_code == 200, undone.text
    back = api("GET", f"/money/entries/{entry}", scope="read").json()
    assert back["on_the_way"] == 3 and back["received_on"] is None and count() == there + 3


def test_the_same_order_a_second_time_needs_a_clear_yes(imports):  # noqa: F811
    first = save(imports, read(imports, SENT, collection="main.json", arrived=True))
    there = sum(quantity for _, _, quantity, *_ in copies_in(imports))
    for text in (SENT, SENT + "\n"):  # the very same file, and the same order in another one
        view = read(imports, text, collection="main.json", arrived=True)
        assert view.plan.duplicate_of == first.result["transaction_id"] and "already recorded" in view.plan.block_reason
        alone = imports.change(view.draft.id, DraftChange(options=OptionsInput(record_purchase=False)))
        assert alone.plan.block_reason == "This order was saved before, so its cards may be there already."
        with pytest.raises(ConflictError):
            save(imports, alone)
    twice = imports.change(view.draft.id, DraftChange(options=OptionsInput(record_purchase=False, again=True)))
    assert twice.plan.block_reason is None
    save(imports, twice)
    assert sum(quantity for _, _, quantity, *_ in copies_in(imports)) == there + 6


@pytest.mark.parametrize("record", [False, True])
def test_an_order_saved_without_its_purchase_is_known_in_every_later_state(imports, record):  # noqa: F811
    save(imports, read(imports, PAID, collection="main.json", arrived=True, record_purchase=False))
    for text in (SENT, ARRIVED, ARRIVED.replace("Purchase #1900000001\n", "")):  # the next states, and without its number
        view = read(imports, text, collection="main.json", arrived=True, record_purchase=record)
        assert view.plan.block_reason == "This order was saved before, so its cards may be there already.", text[:30]
    other = read(imports, ARRIVED.replace("1900000001", "1900000002"), collection="main.json", arrived=True, record_purchase=record)
    assert other.plan.block_reason is None  # an equal order with another number


def test_an_order_whose_purchase_was_deleted_is_still_known(imports):  # noqa: F811
    first = save(imports, read(imports, SENT, collection="main.json", arrived=True))
    imports.ledger.void(first.result["transaction_id"])
    view = read(imports, ARRIVED, collection="main.json", arrived=True)
    assert view.plan.duplicate_of is None and view.draft.options.mode == "prices_only" and view.plan.saves.cards == 0
    adds = imports.change(view.draft.id, DraftChange(options=OptionsInput(mode="add")))
    assert "Its cards were kept. Say whether" in adds.plan.block_reason


def test_an_order_saved_without_its_number_and_a_line_is_known_by_its_document(imports):  # noqa: F811
    bare = read(imports, SENT.replace("Purchase #1900000001\n", ""), collection="main.json", arrived=True)
    row = next(plan.row for plan in bare.plan.rows if plan.row.kind == "card")
    first = save(imports, imports.change_rows(bare.draft.id, RowChange(exclude=True), row_ids=[row.id]))
    assert read(imports, ARRIVED, collection="main.json", arrived=True).plan.duplicate_of == first.result["transaction_id"]
