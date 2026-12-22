"""Exchange rates: those of the European Central Bank, those by hand, and what they do in the ledger. All rates and orders
are invented, and nothing is fetched."""

import asyncio
import io
import json
import os
import re
import zipfile

import pytest

from src.api import routes_rates
from src.api.auth import iter_routes
from src.core.audit import audit
from src.services import backup_service, exchange_rates as rates_module, order_rates
from src.services.exchange_rates import ExchangeRates, RateChanged, merged, read_all, read_recent
from src.services.import_drafts import model as drafts
from src.services.import_drafts.plan import proposed_product
from src.services.import_drafts.service import DraftChange, ImportDraftService, OrderInput, RowChange
from src.services.ledger.model import Transaction
from src.services.ledger.service import ConflictError
from src.services.sources import SourceError, Unreadable
from tests.ledger_helpers import card, line, tx, world  # noqa: F401
from tests.test_import_drafts import imports, read  # noqa: F401
from tests.test_ledger_api import api, ok  # noqa: F401
from tests.test_price_collection import all_rates, make  # noqa: F401

FRIDAY, SATURDAY, SUNDAY, MONDAY = "2026-10-02", "2026-10-03", "2026-10-04", "2026-10-05"
SCOPES = {
    ("GET", "/api/v1/exchange-rates"): "read",
    ("GET", "/api/v1/exchange-rates/{currency}"): "read",
    ("PUT", "/api/v1/exchange-rates/{currency}/{day}"): "write",
    ("DELETE", "/api/v1/exchange-rates/{currency}/{day}"): "write",
    ("POST", "/api/v1/exchange-rates/{currency}/{day}/undo"): "write",
    ("POST", "/api/v1/exchange-rates/{currency}/{day}/entries"): "write",
}


@pytest.fixture
def rates(tmp_path, monkeypatch, world):  # noqa: F811
    store = ExchangeRates(str(tmp_path / "prices"))
    monkeypatch.setattr(rates_module.exchange_rates, "_directory", store.directory)
    store.keep({"2020-03-06": {"USD": 1.13, "JPY": 118.5}, FRIDAY: {"USD": 1.25, "JPY": 160.0, "GBP": 0.8}, MONDAY: {"USD": 1.28, "JPY": 161.0}}, complete=True)
    world.ledger.rates = store.find
    return store


def open_new(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    return open(path, "w")


def said(rate):
    return rate and (rate.day, rate.per_eur, rate.source)


def one(world, number):  # noqa: F811
    entry = world.ledger.get(number)
    return entry.fx_rate, entry.fx_source, entry.fx_day


def buy(world, currency="USD", date=FRIDAY, **more):  # noqa: F811
    return world.ledger.record(tx("buy", line(amount="10.00"), date=date, currency=currency, **more)).result["id"]


# --------------------------------------------------------------------------- the store


def test_a_weekend_has_the_rate_of_the_last_day_before(rates):
    assert said(rates.find("USD", FRIDAY)) == said(rates.find("USD", SUNDAY)) == (FRIDAY, "1.25", "ecb")
    assert said(rates.find("USD", MONDAY)) == (MONDAY, "1.28", "ecb")
    assert rates.find("USD", MONDAY).eur == "0.78125" and rates.find("JPY", FRIDAY).eur == "0.00625"
    assert rates.find("USD", "2020-03-01") is None and rates.find("USD", "2020-03-20") is None  # not from another time
    assert rates.find("XXX", FRIDAY) is None


def test_when_nothing_can_be_fetched_the_newest_rate_stays_for_a_month(rates):
    assert said(rates.find("USD", "2026-10-30")) == (MONDAY, "1.28", "ecb")
    assert rates.find("USD", "2026-11-30") is None
    assert rates.find("GBP", "2026-10-30") is None  # the ECB no longer publishes it, that is something else


def test_a_rate_by_hand_wins_and_no_download_touches_it(rates):
    assert rates.set_by_hand("USD", FRIDAY, "1.3") == (None, "1.3")
    rates.keep({FRIDAY: {"USD": 1.25}, "2026-10-06": {"USD": 1.4}}, complete=True)
    assert said(rates.find("USD", SATURDAY)) == (FRIDAY, "1.3", "hand") and rates.of_ecb("USD", SUNDAY).per_eur == "1.25"
    assert said(rates.find("USD", "2026-10-06")) == ("2026-10-06", "1.4", "ecb")
    rates.set_by_hand("USD", SATURDAY, 1.31)
    assert said(rates.find("USD", SUNDAY)) == (SATURDAY, "1.31", "hand")
    assert rates.series("USD")[FRIDAY] == 1.3
    with pytest.raises(RateChanged):
        rates.set_by_hand("USD", FRIDAY, None, expected="1.29", action="undo")
    rates.set_by_hand("USD", FRIDAY, None, expected="1.3", action="undo")
    assert said(rates.find("USD", FRIDAY)) == (FRIDAY, "1.25", "ecb")
    found = audit.query(entity_type="exchange_rate")["items"]
    assert [entry["action"] for entry in found] == ["undo", "create", "create"] and found[-1]["entity_id"] == f"USD/{FRIDAY}"


def test_a_currency_the_ecb_does_not_have(rates):
    rates.set_by_hand("TWD", FRIDAY, "36.5")
    assert said(rates.find("TWD", "2026-10-20")) == (FRIDAY, "36.5", "hand")
    assert rates.find("TWD", "2026-12-20") is None and rates.find("TWD", "2026-10-01") is None


@pytest.mark.parametrize("currency, day, value", [
    ("EUR", FRIDAY, "1"), ("US", FRIDAY, "1"), ("USD", "1998-12-31", "1"), ("USD", "2999-01-01", "1"), ("USD", FRIDAY, "0"), ("USD", FRIDAY, "-1"),
    ("USD", FRIDAY, "nan"), ("USD", FRIDAY, "1e3"), ("USD", FRIDAY, "1,25"), ("USD", FRIDAY, "999999999")])
def test_what_is_no_rate_is_refused(rates, currency, day, value):
    with pytest.raises(ValueError):
        rates.set_by_hand(currency, day, value)
    assert rates.by_hand() == {}


def test_a_damaged_file_by_hand_is_kept_and_no_rate_is_guessed(rates):
    rates.set_by_hand("USD", FRIDAY, "1.3")
    with open(rates.hand_path, "w") as handle:
        handle.write('{"rates": {"USD"')
    assert rates.find("USD", FRIDAY) is None  # the ECB's may be the wrong one
    with pytest.raises(Unreadable):
        rates.set_by_hand("USD", FRIDAY, "1.4")
    assert open(rates.hand_path).read() == '{"rates": {"USD"'


def test_a_damaged_download_is_fetched_again_and_an_old_file_is_read(rates, tmp_path):
    with open(rates.path, "w") as handle:
        handle.write('{"days": ["2026-10-02"], "per_eur": {"USD": []}}')
    assert rates.find("USD", FRIDAY) is None and not rates.table().complete
    with open(rates.path, "w") as handle:
        json.dump({"schema_version": 1, "usd_per_eur": {FRIDAY: 1.25}}, handle)
    assert said(rates.find("USD", SATURDAY)) == (FRIDAY, "1.25", "ecb") and not rates.table().complete
    assert rates.keep({FRIDAY: {"USD": 1.26, "JPY": 160.0}}) == 0
    assert said(rates.find("JPY", FRIDAY)) == (FRIDAY, "160", "ecb") and rates.of_ecb("USD", SUNDAY).per_eur == "1.26"


def test_the_files_of_the_ecb():
    found = read_all(all_rates())
    assert found == {"2026-12-17": {"USD": 1.2, "JPY": 169.5}, "2004-02-06": {"USD": 1.25, "JPY": 130.0, "CYP": 0.58}}
    held = io.BytesIO()
    with zipfile.ZipFile(held, "w") as archive:
        archive.writestr("x.csv", "Nothing\n1\n")
    for body in (b"", b"<html>", held.getvalue()):
        with pytest.raises(ValueError):
            read_all(body)
    for body in (b"", b"<html>", b'<Cube time="2026-12-18"><Cube currency="USD" rate="1.2.3"/></Cube>'):
        with pytest.raises(ValueError):
            read_recent(body)


def test_the_daily_job_fetches_everything_once(make, monkeypatch):  # noqa: F811
    asyncio.run(make.c.rates())
    assert make.site.calls == [rates_module.ECB_RATES, rates_module.ECB_ALL]
    store = make.a.exchange
    assert store.table().complete and said(store.find("CYP", "2004-02-07")) == ("2004-02-06", "0.58", "ecb")
    asyncio.run(make.c.rates())
    assert make.site.calls[2:] == [rates_module.ECB_RATES]
    # Longer off than the small file reaches back: everything once more, so that there is no gap.
    make.clock.now = make.clock.now.replace(year=2027, month=6, day=1)
    monkeypatch.setattr(rates_module, "now", lambda: make.clock.now)
    make.site.pages[rates_module.ECB_RATES] = '<Cube time="2027-06-01"><Cube currency="USD" rate="1.3"/></Cube>'
    make.site.fail = {rates_module.ECB_ALL: 500}
    asyncio.run(make.c.rates())
    assert make.site.calls[3:] == [rates_module.ECB_RATES, rates_module.ECB_ALL]
    assert not store.table().complete  # the gap is known, although the newest day is there
    make.site.fail = {}
    make.clock.now = make.clock.now.replace(day=2)
    asyncio.run(make.c.rates())
    assert make.site.calls[5:] == [rates_module.ECB_RATES, rates_module.ECB_ALL] and store.table().complete


WEEK = ["2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05", "2026-11-06"]


def published(**changed):
    """A file of five days. ``GBP=(3, 9000)``: the fourth day has another value."""
    usual = {"USD": 1.1, "GBP": 0.87, "JPY": 170.0}
    return {day: {name: changed[name][1] if name in changed and changed[name][0] in (number, None) else value for name, value in usual.items()}
            for number, day in enumerate(WEEK)}


@pytest.mark.parametrize("name, new", [("GBP", 9000), ("GBP", 0.43), ("JPY", 0.0059), ("USD", 9.0)])
def test_a_fetched_rate_counts_at_once_however_far_it_jumps(rates, name, new):
    rates.keep(published())
    assert rates.keep({"2026-11-09": {"USD": 1.1, "GBP": 0.87, "JPY": 170.0, name: new}}) == 1
    assert (rates.find(name, "2026-11-09").day, float(rates.find(name, "2026-11-09").per_eur)) == ("2026-11-09", new)
    rates.set_by_hand(name, "2026-11-09", "2")
    assert said(rates.find(name, "2026-11-09")) == ("2026-11-09", "2", "hand")


@pytest.mark.parametrize("text", ["", "0", "0.0", "-1.1", "N/A", "nan", "1.1.1"])
def test_what_is_no_rate_is_left_out(text):
    body = f'<Cube time="2026-11-02"><Cube currency="USD" rate="1.1"/><Cube currency="GBP" rate="{text}"/></Cube>'
    assert read_recent(body.encode()) == {"2026-11-02": {"USD": 1.1}}


@pytest.mark.parametrize("which", [0, 2, 4])
def test_a_wrong_rate_that_is_stored_is_corrected_by_the_next_file(tmp_path, which):
    store = ExchangeRates(str(tmp_path / "prices"))
    with open_new(store.path) as handle:  # as if an earlier version had believed it
        json.dump({"schema_version": 2, "complete": True, "days": ["2026-10-30", *WEEK], "per_eur": {
            "GBP": [0.87, *(9000 if number == which else 0.87 for number in range(5))], "USD": [1.1] * 6}}, handle)
    assert store.keep(published()) == 0
    assert set(store.table().of("GBP").values()) == {0.87} and store.table().complete
    entry = audit.query(limit=1)["items"][0]
    assert "Corrected the exchange rates of 1 day" in entry["summary"]


def test_a_wrong_first_file_is_corrected_by_the_one_since_1999(tmp_path):
    store = ExchangeRates(str(tmp_path / "prices"))
    store.keep(published(GBP=(None, 9000)))
    days = {f"2020-{month:02}-{day:02}": {"GBP": 0.85} for month in range(1, 13) for day in range(1, 29)}
    store.keep({**days, **published()}, complete=True)
    assert set(store.table().of("GBP").values()) == {0.85, 0.87}


def test_days_that_cannot_be_are_left_out():
    one = '<Cube time="{}"><Cube currency="USD" rate="1.1"/></Cube>'
    assert list(read_recent("".join(map(one.format, ("2099-01-04", "2026-13-45", "2026-12-18"))).encode())) == ["2026-12-18"]
    assert list(read_all(all_rates("2099-01-04,1.1,170,0.5,", "2026-13-45,1.1,170,0.5,", "2026-12-17,1.1,170,0.5,"))) == ["2026-12-17"]
    with pytest.raises(ValueError):
        read_recent(one.format("2099-01-04").encode())


def test_without_the_large_file_the_daily_one_is_kept_and_the_next_run_tries_again(make):  # noqa: F811
    make.site.fail = {rates_module.ECB_ALL: 500}
    assert asyncio.run(make.c.rates())["new_days"] == 2
    assert not make.a.exchange.table().complete
    make.site.fail = {rates_module.ECB_RATES: 500}
    make.clock.now = make.clock.now.replace(day=24)
    with pytest.raises(SourceError):
        asyncio.run(make.c.rates())
    assert said(make.a.exchange.find("USD", "2026-12-24")) == ("2026-12-18", "1.1", "ecb")  # the last good ones stay


def test_a_restore_keeps_the_days_of_both(tmp_path):
    here, there = tmp_path / "here", tmp_path / "there"
    ExchangeRates(str(here / "prices")).keep({MONDAY: {"USD": 1.28}}, complete=True)
    (there / "prices").mkdir(parents=True)
    (there / "prices" / "rates.json").write_text(json.dumps({"usd_per_eur": {FRIDAY: 1.25}}))
    assert backup_service._keep_price_days(str(here), str(there))[1] is True
    both = ExchangeRates(str(there / "prices"))
    assert both.series("USD") == {FRIDAY: 1.25, MONDAY: 1.28} and both.table().complete
    assert merged({}, {"days": 3}) is None


def test_an_older_backup_replaces_no_newer_rate_and_hides_no_gap(tmp_path):
    here, there = tmp_path / "here", tmp_path / "there"
    old, now = ExchangeRates(str(there / "prices")), ExchangeRates(str(here / "prices"))
    old.keep({"2026-01-05": {"USD": 1.1}, FRIDAY: {"USD": 1.2}}, complete=True)
    old.set_by_hand("USD", FRIDAY, "1.3")
    old.set_by_hand("TWD", FRIDAY, "36")
    now.keep({FRIDAY: {"USD": 1.25}, MONDAY: {"USD": 1.28}})  # the days before are missing, and it knows that
    now.set_by_hand("USD", FRIDAY, "1.24")
    now.set_by_hand("USD", MONDAY, "1.27")
    assert backup_service._keep_price_days(str(here), str(there))[1] is True
    both = ExchangeRates(str(there / "prices"))
    assert both.table().of("USD") == {"2026-01-05": 1.1, FRIDAY: 1.25, MONDAY: 1.28}
    assert not both.table().complete  # so everything is fetched once more
    assert both.by_hand() == {"USD": {FRIDAY: "1.24", MONDAY: "1.27"}, "TWD": {FRIDAY: "36"}}


def test_rates_are_in_a_backup(tmp_path):
    store = ExchangeRates(str(tmp_path / "prices"))
    store.keep({FRIDAY: {"USD": 1.25}})
    store.set_by_hand("USD", FRIDAY, "1.3")
    assert [rel for rel, _ in backup_service.iter_data_files(str(tmp_path)) if rel.startswith("prices/")] == ["prices/rates-by-hand.json", "prices/rates.json"]


# --------------------------------------------------------------------------- in the ledger


def test_an_entry_without_a_rate_gets_that_of_its_day(world, rates):  # noqa: F811
    assert one(world, buy(world, date=SUNDAY)) == ("0.8", "ecb", FRIDAY)
    assert one(world, buy(world, "JPY", fx_rate="0.01")) == ("0.01", "typed", None)
    assert one(world, buy(world, fx_rate="0.8000001")) == ("0.8", "ecb", FRIDAY)  # what a page shows of the listed rate
    assert one(world, buy(world, "XXX")) == (None, None, None)
    assert one(world, buy(world, "EUR")) == (None, None, None)
    assert "fx_source" not in world.ledger.get(buy(world, "EUR")).model_dump()


def test_a_saved_rate_stays_unless_the_day_changes(world, rates):  # noqa: F811
    listed, typed = buy(world), buy(world, fx_rate="0.9")
    rates.set_by_hand("USD", FRIDAY, "1.6")
    change = lambda number, **more: world.ledger.update(number, tx("buy", {**line(amount="11.00"), "id": "1"}, **{"date": FRIDAY, "currency": "USD", **more}))  # noqa: E731
    change(listed), change(typed)
    assert one(world, listed) == ("0.8", "ecb", FRIDAY) and one(world, typed) == ("0.9", "typed", None)
    change(listed, date=MONDAY), change(typed, date=MONDAY)
    assert one(world, listed) == ("0.78125", "ecb", MONDAY) and one(world, typed) == ("0.9", "typed", None)
    change(listed, date=MONDAY, fx_rate="0.5")
    assert one(world, listed) == ("0.5", "typed", None)
    change(listed, date=MONDAY, currency="JPY")
    assert one(world, listed) == ("0.006211180124", "ecb", MONDAY)


def test_what_a_program_sends_back_goes_with_the_day_and_the_currency(world, rates):  # noqa: F811
    """It read the entry, changed one field and sends everything, as programs from before do."""
    def send(number, **more):
        entry = world.ledger.get(number)
        given = {"date": entry.date, "currency": entry.currency, "fx_rate": entry.fx_rate, **more}
        return world.ledger.update(number, tx("buy", {**line(amount="10.00"), "id": "1"}, **given)).warnings

    number = buy(world)
    send(number, date=MONDAY)
    assert one(world, number) == ("0.78125", "ecb", MONDAY)
    send(number, currency="JPY")
    assert one(world, number) == ("0.006211180124", "ecb", MONDAY)
    assert "No exchange rate for XXX" in send(number, currency="XXX")[0] and one(world, number) == (None, None, None)
    typed = buy(world, fx_rate="0.9")
    send(typed, date=MONDAY)
    assert one(world, typed) == ("0.9", "typed", None)
    send(typed, currency="JPY")  # it was dollars
    assert one(world, typed) == ("0.006211180124", "ecb", MONDAY)


def test_a_typed_rate_can_be_taken_back_and_one_like_the_list_stays_typed(world, rates):  # noqa: F811
    number = buy(world, fx_rate="0.8", fx_source="typed")
    assert one(world, number) == ("0.8", "typed", None)
    rates.set_by_hand("USD", FRIDAY, "2")
    found = order_rates.affected(world.ledger, "USD", FRIDAY)
    assert found.change == [] and found.own == 1
    send = lambda **more: world.ledger.update(number, tx("buy", {**line(amount="10.00"), "id": "1"}, **{"date": FRIDAY, "currency": "USD", **more}))  # noqa: E731
    send()
    assert one(world, number) == ("0.8", "typed", None)  # left out: as it was
    send(currency="JPY", fx_rate="0.8", fx_source="typed")
    assert one(world, number) == ("0.8", "typed", None)
    send(currency="USD", fx_rate=None)
    assert one(world, number) == ("0.5", "hand", FRIDAY)


def test_orders_without_a_rate_are_filled_in_at_once_and_only_those(world, rates):  # noqa: F811
    world.ledger.rates = lambda currency, day: None  # as an earlier version saved them
    empty = [buy(world), buy(world, "JPY", SUNDAY), buy(world, date="2020-03-08")]
    others = [buy(world, fx_rate="0.7"), buy(world, "EUR"), buy(world, "XXX"), buy(world, date="2019-01-01")]
    before = {number: world.ledger.get(number) for number in others}
    world.ledger.rates = rates.find
    count = len(world.ledger.operations())
    assert order_rates.without_rate(world.ledger) == 5
    assert order_rates.fill_missing(world.ledger) == 3
    assert [one(world, number) for number in empty] == [("0.8", "ecb", FRIDAY), ("0.00625", "ecb", FRIDAY), ("0.884955752212", "ecb", "2020-03-06")]
    assert {number: world.ledger.get(number) for number in others} == before
    done = world.ledger.operations()[0]
    assert len(world.ledger.operations()) == count + 1 and "3 entries" in done["summary"]
    assert any(entry["summary"] == done["summary"] for entry in audit.query(limit=5)["items"])
    assert order_rates.fill_missing(world.ledger) == 0

    world.ledger.undo(done["id"])
    assert [one(world, number)[0] for number in empty] == [None] * 3
    assert order_rates.fill_missing(world.ledger) == 0  # somebody did not want it
    later = buy(world, "XXX")
    rates.set_by_hand("XXX", FRIDAY, "2")
    assert order_rates.fill_missing(world.ledger) == 2 and one(world, later) == ("0.5", "hand", FRIDAY)


def test_a_changed_rate_reaches_saved_orders_only_when_asked(world, rates):  # noqa: F811
    friday, sunday, typed, monday = buy(world), buy(world, date=SUNDAY), buy(world, fx_rate="0.9"), buy(world, date=MONDAY)
    rates.set_by_hand("USD", FRIDAY, "1.6")
    found = order_rates.affected(world.ledger, "USD", FRIDAY)
    assert sorted(found.change) == sorted([friday, sunday]) and found.own == 1
    assert one(world, friday)[0] == "0.8"
    done = order_rates.apply(world.ledger, "USD", FRIDAY)
    assert one(world, friday) == one(world, sunday) == ("0.625", "hand", FRIDAY)
    assert one(world, typed)[0] == "0.9" and one(world, monday)[0] == "0.78125"
    rates.set_by_hand("USD", FRIDAY, None)
    assert len(order_rates.affected(world.ledger, "USD", FRIDAY).change) == 2  # those that had the rate by hand
    world.ledger.undo(done.operation_id)
    assert one(world, friday)[0] == "0.8" and order_rates.affected(world.ledger, "USD", FRIDAY).change == []


def test_a_rate_by_hand_on_a_weekend_reaches_the_orders_of_that_day(world, rates):  # noqa: F811
    friday, sunday = buy(world), buy(world, date=SUNDAY)
    rates.set_by_hand("USD", SATURDAY, "1.6")
    assert order_rates.affected(world.ledger, "USD", SATURDAY).change == [sunday]
    order_rates.apply(world.ledger, "USD", SATURDAY)
    rates.set_by_hand("USD", SATURDAY, None)
    assert order_rates.affected(world.ledger, "USD", SATURDAY).change == [sunday]
    order_rates.apply(world.ledger, "USD", SATURDAY)
    assert one(world, sunday) == one(world, friday) == ("0.8", "ecb", FRIDAY)


def test_an_import_does_not_take_a_rate_that_is_sent_back_for_a_typed_one(rates):
    draft = drafts.Draft(id="imp-1", order={"date": FRIDAY, "currency": "USD"}, kind="csv")
    send = lambda **order: ImportDraftService._set_order(draft, OrderInput(**order))  # noqa: E731
    send(seller="Shop", fx_rate="0.8", date=FRIDAY, currency="USD")
    assert draft.order.fx_rate is None
    send(fx_rate="0.8", date=MONDAY)
    assert draft.order.rate("USD") == "0.78125"
    send(fx_rate="0.78125", currency="JPY")
    assert draft.order.rate("JPY") == "0.006211180124" and draft.order.fx_rate is None
    send(fx_rate="0.5")
    send(fx_rate="0.5", seller="Other")
    assert draft.order.fx_rate == "0.5"
    send(fx_rate="0.5", currency="USD")
    assert draft.order.fx_rate is None
    send(fx_rate="0.78125", fx_source="typed")
    assert draft.order.fx_rate == "0.78125"
    send(fx_rate=None)
    assert draft.order.fx_rate is None and draft.order.rate("USD") == "0.78125"


def test_each_row_of_a_table_has_the_rate_of_its_own_day(imports, rates, api, monkeypatch):  # noqa: F811
    today = drafts.date_type.today().isoformat()
    monkeypatch.setattr(rates_module, "check_day", lambda day: day)
    rates.set_by_hand("USD", today, "4")
    head = "name,set_code,quantity,edition,storage,price,purchase date\n"
    rows = ["Box,$3.00,2020-03-08", f"Shelf,$3.00,{SUNDAY}", ",$3.00,", "Desk,€3.00,2020-03-08"]
    view = read(imports, head + "".join(f"Test Dragon,TDE-EN001,1,1st,{row}\n" for row in rows))
    view = imports.change(view.draft.id, DraftChange(order={"currency": "EUR"}))
    assert [(r.rates["unit"].basis, r.rates["unit"].day) if r.rates else None for r in view.plan.rows] == [("day", "2020-03-06"), ("day", FRIDAY), ("today", today), None]
    assert [(use.basis, use.prices, use.eur, use.day) for use in view.plan.saves.rates] == [("day", 2, None, None), ("today", 1, "0.25", today)]
    path = f"/imports/{view.draft.id}"
    assert ok(api("GET", path))["saves"]["rates"][1] == {"currency": "USD", "basis": "today", "prices": 1, "eur": "0.25", "day": today}
    assert ok(api("GET", f"{path}/rows"))["rows"][0]["unit_rate"] == {"eur": "0.884955752212", "basis": "day", "day": "2020-03-06"}
    base = view.plan.base
    rates.set_by_hand("USD", today, "2")  # what was shown is no longer true
    with pytest.raises(ConflictError):
        imports.commit(view.draft.id, revision=view.draft.revision, base=base)
    typed = imports.change(view.draft.id, DraftChange(order={"rates": {"USD": "0.5"}}))
    assert [(use.basis, use.prices, use.eur) for use in typed.plan.saves.rates] == [("typed", 3, "0.5")]
    view = imports.change(view.draft.id, DraftChange(order={"rates": {"USD": None}}))
    imports.commit(view.draft.id, revision=view.draft.revision, base=view.plan.base)
    paid = {e.storage_location: e.purchase_price for card in imports.store.load_collection("main.json").cards for v in card.variants for e in v.entries}
    assert {name: paid[name] for name in ("Box", "Shelf", None, "Desk")} == {"Box": pytest.approx(2.6549), "Shelf": 2.4, None: 1.5, "Desk": 3.0}


def test_a_changed_rate_is_noticed_also_among_rows_of_several_days(imports, rates):  # noqa: F811
    head = "name,set_code,quantity,edition,storage,price,purchase date\n"
    view = read(imports, head + f"Test Dragon,TDE-EN001,1,1st,Box,$3.00,{FRIDAY}\nTest Dragon,TDE-EN001,1,1st,Shelf,$3.00,{MONDAY}\n")
    assert [(use.eur, use.day) for use in view.plan.saves.rates] == [(None, None)]  # the summary cannot name one
    rates.set_by_hand("USD", MONDAY, "1.5")
    with pytest.raises(ConflictError, match="^an exchange rate changed meanwhile"):
        imports.commit(view.draft.id, revision=view.draft.revision, base=view.plan.base)
    now = imports.get(view.draft.id)
    imports.commit(now.draft.id, revision=now.draft.revision, base=now.plan.base)
    paid = {e.storage_location: e.purchase_price for card in imports.store.load_collection("main.json").cards for v in card.variants for e in v.entries}
    assert (paid["Box"], paid["Shelf"]) == (2.4, 2.0)


def test_a_refused_import_says_what_changed_also_if_a_rate_did_too(imports, rates):  # noqa: F811
    view = read(imports, f"name,set_code,quantity,edition,storage,price,purchase date\nTest Dragon,TDE-EN001,1,1st,Box,$3.00,{MONDAY}\n")
    other = read(imports, "name,set_code,quantity,edition,storage\nTest Dragon,TDE-EN001,1,1st,Box\n")
    imports.commit(other.draft.id, revision=other.draft.revision, base=other.plan.base)
    rates.set_by_hand("USD", MONDAY, "1.5")
    with pytest.raises(ConflictError, match="^the collection, a product or a purchase changed meanwhile"):
        imports.commit(view.draft.id, revision=view.draft.revision, base=view.plan.base)


def test_a_rate_for_prices_without_one_leaves_the_others_the_rate_of_their_day(imports, rates, api):  # noqa: F811
    head = "name,set_code,quantity,edition,storage,price,purchase date\n"
    view = read(imports, head + f"Test Dragon,TDE-EN001,1,1st,Box,$3.00,{FRIDAY}\nTest Dragon,TDE-EN001,1,1st,Shelf,$3.00,2019-05-01\n")
    path = f"/imports/{view.draft.id}"
    assert view.plan.saves.lost_prices == {"USD": 1}
    draft = ok(api("PATCH", path, {"order": {"missing_rates": {"USD": "0.5"}}}))
    assert draft["order"]["missing_rates"] == {"USD": "0.5"} and draft["block_reason"] is None and draft["saves"]["lost_prices"] == {}
    assert [(use["basis"], use["prices"], use["eur"]) for use in draft["saves"]["rates"]] == [("day", 1, "0.8"), ("typed", 1, "0.5")]

    def change_order(**order):
        return imports.change(view.draft.id, DraftChange(order=order)).draft.order

    # One for all prices replaces it, and taken away again nothing is left of either.
    assert change_order(rates={"USD": "0.6"}).missing_rates == {}
    assert change_order(rates={"USD": None}).typed("USD", "2019-05-01") is None
    assert api("PATCH", path, {"order": {"missing_rates": {"dollar": "0.5"}}}).status_code == 422
    change_order(missing_rates={"USD": "0.5"})
    now = imports.get(view.draft.id)
    imports.commit(now.draft.id, revision=now.draft.revision, base=now.plan.base)
    paid = {e.storage_location: e.purchase_price for card in imports.store.load_collection("main.json").cards for v in card.variants for e in v.entries}
    assert (paid["Box"], paid["Shelf"]) == (2.4, 1.5)


@pytest.mark.parametrize("away", [{"rates": {"USD": None}}, {"fx_rate": None, "currency": "USD"}, {"missing_rates": {"USD": None}}])
def test_a_rate_for_prices_without_one_can_be_taken_away_at_once(imports, rates, away):  # noqa: F811
    view = read(imports, "name,set_code,quantity,edition,storage,price,purchase date\n"
                         f"Test Dragon,TDE-EN001,1,1st,Box,$3.00,{FRIDAY}\nTest Dragon,TDE-EN001,1,1st,Shelf,$3.00,2019-05-01\n")
    imports.change(view.draft.id, DraftChange(order={"currency": "USD"}))
    before = imports.change(view.draft.id, DraftChange(order={"missing_rates": {"USD": "0.5"}}))
    after = imports.change(view.draft.id, DraftChange(order=away))
    assert after.draft.revision == before.draft.revision + 1 and after.plan.saves.lost_prices == {"USD": 1}
    assert imports.get(view.draft.id).draft.order.missing_rates == {}


def test_an_order_of_a_day_without_a_rate_is_recorded_with_the_one_entered_for_it(imports, rates):  # noqa: F811
    view = read(imports, "Order #9200019\nSeller: Fictional Cards\nPaid on: 01.05.2019\nYugioh Singles:\n1 Test Dragon 001 EN NM TDE UR First Edition 3,00 USD\nTotal: 3,00 USD\n")
    number = view.draft.id
    view = imports.change(number, DraftChange(order={"missing_rates": {"USD": "0.5"}}))
    # Sent back with the other details as it was shown, it stays what it is.
    order = imports.change(number, DraftChange(order={"seller": "Other", "fx_rate": "0.5"})).draft.order
    assert (order.fx_rate, order.missing_rates, order.rate("USD")) == (None, {"USD": "0.5"}, "0.5")
    imports.ledger.rates = rates.find
    now = imports.get(number)
    imports.commit(number, revision=now.draft.revision, base=now.plan.base)
    assert [(tx.date, tx.fx_rate, tx.fx_source) for tx in imports.ledger.records("tx", Transaction).values()] == [("2019-05-01", "0.5", "typed")]


def test_sealed_products_of_an_import_have_the_day_of_their_row(imports, rates):  # noqa: F811
    view = read(imports, "Order #9200009\nSeller: Fictional Cards\nPaid on: 05.10.2026\nYugioh Boosters:\n1 Test Defenders Booster Box EN TDE sealed 50,00 EUR\n"
                         "1 Test Knights Booster Box EN TLK sealed 40,00 EUR\nTotal: 90,00 EUR\n")
    number = view.draft.id
    first, second = view.draft.rows
    for plan in view.plan.rows:
        imports.change_rows(number, RowChange(new_product=proposed_product(plan.row)), row_ids=[plan.row.id])
    imports.change_rows(number, RowChange(purchase_date="2020-03-08"), row_ids=[first.id])
    view = imports.change(number, DraftChange(options={"record_purchase": False}, order={"currency": "USD"}))
    assert [(use.basis, use.prices) for use in view.plan.saves.rates] == [("day", 2)]
    imports.ledger.rates = rates.find
    imports.commit(number, revision=view.draft.revision, base=view.plan.base)
    made = sorted((tx.date, tx.fx_rate, tx.fx_day) for tx in imports.ledger.records("tx", Transaction).values())
    assert made == [("2020-03-08", "0.884955752212", "2020-03-06"), (MONDAY, "0.78125", MONDAY)]


def test_an_import_uses_the_rate_of_the_order_until_one_is_typed(rates):
    order = drafts.Order(currency="USD", date=SUNDAY, rates={"GBP": "1.1"})
    assert (order.rate(None), order.rate("JPY"), order.rate("GBP"), order.rate("EUR"), order.rate("XXX")) == ("0.8", "0.00625", "1.1", "1", None)
    order.fx_rate = "0.9"
    assert order.rate("USD") == "0.9" and order.listed("USD") is None
    assert drafts.Order(currency="EUR").rate(None) == "1"


def test_entries_written_before_are_read_and_compared_as_they_are():
    raw = tx("buy", line(), currency="USD")
    entry = Transaction(id="t", type="buy", date=FRIDAY, currency="USD", lines=[{"id": "1", "item": raw.lines[0].item}])
    assert not {"fx_source", "fx_day"} & entry.model_dump(mode="json").keys()


# --------------------------------------------------------------------------- the API


def test_every_route_enforces_its_scope(api):  # noqa: F811
    assert {(method, route.path) for route in iter_routes(routes_rates.router.routes) for method in route.methods} == set(SCOPES)
    for (method, path), needed in SCOPES.items():
        path = re.sub(r"\{day\}", FRIDAY, path.removeprefix("/api/v1").replace("{currency}", "USD"))
        assert api(method, path, scope=None).status_code == 401, path
        if needed == "write":
            assert api(method, path, {}, scope="read").status_code == 403, path


def test_look_up_change_apply_and_undo_over_http(api, world, rates):  # noqa: F811
    found = ok(api("GET", "/exchange-rates/USD", scope="read", date=SUNDAY))
    assert found == {"currency": "USD", "date": SUNDAY, "ecb": "1.25", "by_hand": None,
                     "rate": {"currency": "USD", "day": FRIDAY, "per_eur": "1.25", "eur": "0.8", "source": "ecb"}}
    assert ok(api("GET", "/exchange-rates/XXX", scope="read"))["rate"] is None
    assert api("GET", "/exchange-rates/EUR", scope="read").status_code == 422
    number = ok(api("POST", "/ledger/transactions", {
        "type": "buy", "date": FRIDAY, "currency": "USD", "lines": [{"item": card(1).item().model_dump(mode="json"), "amount": "10.00"}]}), 201)["transaction"]["id"]

    saved = ok(api("PUT", f"/exchange-rates/USD/{FRIDAY}", {"per_eur": "1.6"}))
    assert saved == {"was": None, "now": "1.6", "entries": 1, "own": 0}
    assert api("PUT", f"/exchange-rates/USD/{FRIDAY}", {"per_eur": "abc"}).status_code == 422
    listed = ok(api("GET", "/exchange-rates", scope="read"))
    assert listed["by_hand"] == [{"currency": "USD", "day": FRIDAY, "per_eur": "1.6", "ecb": "1.25"}]
    assert (listed["used"], listed["first_day"], listed["newest_day"], listed["complete"], listed["without_rate"]) == (["USD"], "2020-03-06", MONDAY, True, 0)

    applied = ok(api("POST", f"/exchange-rates/USD/{FRIDAY}/entries"))
    assert applied["entries"] == 1 and one(world, number) == ("0.625", "hand", FRIDAY)
    ok(api("POST", "/ledger/undo", {"operation_id": applied["operation_id"]}))
    assert one(world, number)[0] == "0.8"

    back = {"was": saved["was"], "now": saved["now"]}
    assert ok(api("POST", f"/exchange-rates/USD/{FRIDAY}/undo", back))["now"] is None
    assert api("POST", f"/exchange-rates/USD/{FRIDAY}/undo", back).status_code == 409
    ok(api("PUT", f"/exchange-rates/TWD/{FRIDAY}", {"per_eur": "36.5"}))
    assert ok(api("DELETE", f"/exchange-rates/TWD/{FRIDAY}")) == {"was": "36.5", "now": None, "entries": 0, "own": 0}
    assert ok(api("POST", f"/exchange-rates/TWD/{FRIDAY}/entries")) == {"entries": 0, "operation_id": None}
