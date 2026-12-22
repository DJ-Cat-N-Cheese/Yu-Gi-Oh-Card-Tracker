"""What a scan says once its copies are gone: sold, lost or only removed. Cards and prices are invented."""

import pytest

from src.services import scan_departures
from src.services.ledger.model import ItemRef
from src.services.ledger.service import TransactionInput
from src.services.sales import ApplyTo, SaleService
from tests.api_coverage_helpers import client, env, history  # noqa: F401
from tests.test_card_scan_links import API, combined, scans  # noqa: F401
from tests.test_card_scans import FILE, change, entry, move, old, start, store, undo  # noqa: F401

DAY = "2026-12-20"
CARD = ItemRef(kind="card", key="1/v", label="Blue-Eyes White Dragon")


def leave(service, quantity=1, **kind):
    data = TransactionInput(type=kind.pop("type", "adjust"), date=DAY, lines=[{"item": CARD, "quantity": quantity, **kind}])
    choice = {"line": 0, "quantity": quantity, "condition": "Near Mint", "language": "EN", "first_edition": False, "storage": "Box"}
    return SaleService(service).record(data, ApplyTo(collection=FILE, entries=[choice]))


@pytest.fixture
def bought(combined):  # noqa: F811
    combined.ledger.record(TransactionInput(type="buy", date="2026-12-01", lines=[{"item": CARD, "quantity": 2, "amount": "2.00"}]))
    return combined


def shown(client):  # noqa: F811
    [scan] = client.get(f"{API}/card-pictures/1").json()["scans"]
    assert client.get(f"{API}/card-scans").json()["items"][0]["departure"] == scan["departure"]
    return scan["departure"]


@pytest.mark.parametrize("kind, how", [({"type": "sell", "amount": "9.00"}, "sold"), ({"reason": "lost"}, "lost"),
                                       ({"reason": "given_away"}, "given_away"), ({"reason": "damaged"}, "damaged")])
def test_a_ledger_entry_says_what_became_of_the_copy_and_undo_brings_the_scan_back(client, scans, bought, kind, how):  # noqa: F811
    [scan] = scans(entry(2))
    assert shown(client) is None
    done = leave(bought, 1, **dict(kind))
    assert shown(client) is None  # one of the two is still there
    bought.undo(done.operation_id)
    done = leave(bought, 2, **kind)
    assert shown(client) == {"how": how, "date": DAY}
    bought.undo(done.operation_id)
    assert shown(client) is None
    assert client.get(f"{API}/card-scans").json()["items"][0]["link"] == {**scan["link"], "gone_at": None}


def test_a_copy_that_was_moved_before_the_sale(client, scans, bought, env):  # noqa: F811
    scans(entry(1, "Binder"))
    change(env.pm, move(1, "Binder", "Box"))
    leave(bought, type="sell", amount="9.00")
    assert shown(client) == {"how": "sold", "date": DAY}


def test_a_copy_that_was_only_removed_is_not_called_sold(client, scans, bought, env):  # noqa: F811
    scans(entry(1))
    change(env.pm, lambda collection: collection.cards.clear())
    assert shown(client)["how"] == "removed"
    undo(env.pm)
    assert shown(client) is None


def test_the_day_follows_the_ledger_and_without_its_entry_the_copy_was_removed(client, scans, bought):  # noqa: F811
    scans(entry(1))
    sale = leave(bought, type="sell", amount="9.00").result["id"]
    number = bought.ledger.get(sale).lines[0].id
    earlier = TransactionInput(type="sell", date="2026-12-10", lines=[{"id": number, "item": CARD, "quantity": 1, "amount": "9.00"}])
    bought.ledger.update(sale, earlier)
    assert shown(client) == {"how": "sold", "date": "2026-12-10"}
    bought.ledger.void(sale)
    assert shown(client)["how"] == "removed"


def test_without_the_log_the_scans_are_still_shown(client, scans, env, monkeypatch):  # noqa: F811
    scans(entry(1))
    env.pm.delete_collection(FILE)

    def broken(_scans):
        raise OSError("not readable")
    monkeypatch.setattr("src.api.routes_pictures.departures", broken)
    [scan] = client.get(f"{API}/card-pictures/1").json()["scans"]
    assert scan["link"]["gone_at"] and scan["departure"] is None
    assert scan_departures.departures([]) == {}
