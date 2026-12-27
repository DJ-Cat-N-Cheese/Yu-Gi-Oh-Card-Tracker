"""Whom the orders are from. Every name and number is invented."""

import pytest

from src.services import operations
from src.services.ledger.model import Transaction
from src.services.money_entries import MoneyEntries
from src.services.sellers import Sellers
from tests.ledger_helpers import world  # noqa: F401
from tests.test_ledger_api import api, ok  # noqa: F401
from tests.test_money_entries import entry, line, listed, record, sent
from tests.test_old_orders import save_old, service  # noqa: F401


def bought(api, seller, *lines, moments=None, platform="cardmarket", **more):  # noqa: F811
    tx = record(api, "buy", *lines, counterparty=seller, platform=platform, **more)
    if moments:
        shown = entry(api, tx["id"])
        ok(api("PUT", f"/money/entries/{tx['id']}", {**sent(shown), "received_on": (moments.get("arrived") or "")[:10] or None, "moments": moments},
               revision=shown["revision"]))
    return tx["id"]


def sellers(api):  # noqa: F811
    return ok(api("GET", "/money/sellers", scope="read"))


@pytest.fixture(autouse=True)
def without_the_other_orders(service):  # noqa: F811
    save_old(service, [])


def test_what_is_known_about_a_seller(world, service, api):  # noqa: F811
    bought(api, "Turmspringer-Karten", line(1, 2, "3.00"), date="2026-11-01",
           moments={"paid": "2026-11-01", "sent": "2026-11-02T18:00", "arrived": "2026-11-05"})
    bought(api, "Turmspringer-Karten", line(2, 1, "1.50"), line(3), date="2026-11-10", moments={"paid": "2026-11-10", "sent": "2026-11-14"})
    bought(api, "Turmspringer-Karten", line(4, 3, "2.00", expected=2), date="2026-11-20", currency="GBP", fx_rate="1.2")
    bought(api, "", line(5, 1, "1.00"))
    found = sellers(api)
    one, = found["sellers"]
    assert found["orders_without_seller"] == 1 and found["alike"] == []
    assert {name: one[name] for name in ("name", "orders", "copies", "first_order", "last_order", "on_the_way", "not_received")} == {
        "name": "Turmspringer-Karten", "orders": 3, "copies": 7, "first_order": "2026-11-01", "last_order": "2026-11-20", "on_the_way": 2, "not_received": 0}
    assert one["spent"] == [{"currency": "EUR", "amount": "4.50", "without_price": 1}, {"currency": "GBP", "amount": "2.00", "without_price": 0}]
    assert (one["days_until_sent"], one["days_until_sent_of"], one["days_in_transit"], one["days_in_transit_of"]) == (3, 2, 3, 1)
    assert listed(api, seller=one["id"])["total"] == 3
    assert ok(api("GET", f"/money/sellers/{one['id']}", scope="read")) == one


def test_nothing_is_known_without_dates(world, service, api):  # noqa: F811
    bought(api, "Turmspringer-Karten", line(1))
    one, = sellers(api)["sellers"]
    assert one["days_until_sent"] is None and one["days_in_transit"] is None
    assert one["spent"] == [{"currency": "EUR", "amount": "0.00", "without_price": 1}]


def test_the_same_name_written_differently_is_only_offered(world, service, api):  # noqa: F811
    old = bought(api, "- Turmspringer-Karten", line(1, 1, "1.00"), date="2026-10-01")
    bought(api, "Turmspringer-Karten", line(2, 1, "1.00"), date="2026-11-01")
    bought(api, "turmspringer karten", line(3, 1, "1.00"), date="2026-11-02")
    bought(api, "Turmspringer-Karten", line(4, 1, "1.00"), platform="anothershop")
    bought(api, "Somebody Else", line(5, 1, "1.00"))
    found = sellers(api)
    assert len(found["sellers"]) == 5 and [len(group) for group in found["alike"]] == [3]
    by_name = {(s["platform"], s["name"]): s["id"] for s in found["sellers"]}
    first, second, third = (by_name["cardmarket", name] for name in ("- Turmspringer-Karten", "Turmspringer-Karten", "turmspringer karten"))

    joined = ok(api("POST", "/money/sellers/join", {"sellers": [first, second], "name": "Turmspringer-Karten"}, key="j-1"))
    one = next(s for s in joined["sellers"]["sellers"] if s["id"] == second)
    assert one["names"] == ["- Turmspringer-Karten", "Turmspringer-Karten"] and one["orders"] == 2
    assert sorted(joined["sellers"]["alike"][0]) == sorted([second, third])
    assert entry(api, old)["counterparty"] == "- Turmspringer-Karten"  # an order keeps what it says
    assert ok(api("GET", f"/money/sellers/{entry(api, old)['seller_id']}", scope="read"))["id"] == second
    assert listed(api, seller=second)["total"] == listed(api, seller=first)["total"] == 2

    assert ok(api("POST", "/money/sellers/apart", {"sellers": [second, third]}))["sellers"]["alike"] == []
    assert api("POST", "/money/sellers/join", {"sellers": [second, by_name["anothershop", "Turmspringer-Karten"]]}).status_code == 422
    assert api("POST", "/money/sellers/join", {"sellers": [first, second]}).status_code == 422  # they are one already
    ok(api("POST", "/ledger/undo", {"operation_id": joined["operation_id"]}))
    assert len(sellers(api)["sellers"]) == 5

    again = ok(api("POST", "/money/sellers/join", {"sellers": [first, second, third]}))  # changed their mind
    assert len(again["sellers"]["sellers"]) == 3 and again["sellers"]["alike"] == []
    assert len(ok(api("POST", f"/money/sellers/{first}/separate"))["sellers"]["sellers"]) == 5
    assert api("POST", f"/money/sellers/{first}/separate").status_code == 409
    assert api("GET", "/money/sellers/sl-000000000000", scope="read").status_code == 404


@pytest.mark.parametrize("what", ["join", "apart", "separate"])
def test_a_word_about_sellers_waits_for_the_operations_before_the_journal(world, service, api, monkeypatch, what):  # noqa: F811
    """Saving an import takes the lock of the operations first and then that of the journal; the other way round both would wait for ever."""
    scanned = bought(api, "- Turmspringer-Karten", line(1, 1, "1.00"))
    bought(api, "Turmspringer-Karten", line(2, 1, "1.00"))

    def ticked_off(draft):
        tx = draft.all("tx", Transaction)[scanned].model_copy(deep=True)
        tx.lines[0].arrived = ["scan-1"]  # only with such a line are the operations asked
        draft.put_transaction(tx)
        return {}

    world.ledger.run("ticked off", ticked_off)
    mine, ids = Sellers(MoneyEntries(service)), [one["id"] for one in sellers(api)["sellers"]]
    if what == "separate":
        mine.join(ids)
    combined = operations.operations
    journal, theirs, listed, seen = world.ledger.journal.lock, combined.reading(), combined.list, []

    def watched(*args, **more):
        if journal._is_owned():
            seen.append(theirs._is_owned())
        return listed(*args, **more)

    monkeypatch.setattr(combined, "list", watched)
    {"join": lambda: mine.join(ids), "apart": lambda: mine.apart(ids), "separate": lambda: mine.separate(ids[0])}[what]()
    assert seen and all(seen)


def test_seller_list_and_count_use_the_same_platform_spelling(world, service, api):  # noqa: F811
    for index, platform in enumerate(("-", "___", "", "Card Market", "CARD-MARKET", "Other"), 1):
        bought(api, "Fictional Shop", line(index), platform=platform)
    groups = sellers(api)["sellers"]
    assert sorted(group["orders"] for group in groups) == [1, 2, 3]
    for group in groups:
        assert listed(api, seller=group["id"])["total"] == group["orders"]
