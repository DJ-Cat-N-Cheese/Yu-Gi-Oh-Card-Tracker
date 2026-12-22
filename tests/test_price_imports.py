"""Prices from files, an address or the card database: saved in one write, taken back exactly, nothing private asked."""

import asyncio
import json
import subprocess
import sys
import threading
import time
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
from aiohttp import web

from src.core.audit import audit
from src.core.models import ApiCard
from src.services import price_import, price_page, price_pages, public_file, remote_picture, updates
from src.services.jobs import JobRun
from src.services.market_values import CardRef
from src.services.price_history import PriceHistoryStore
from src.services.pricing_service import pricing_service
from src.services.ygo_api import ygo_service
from tests.web_helpers import WEB, server  # noqa: F401  (fixture)

URL = "/api/v1/prices/imports"
CARD = ApiCard(**{
    "id": 1001, "name": "Demo Dragon", "type": "Normal Monster", "frameType": "normal", "desc": "",
    "card_sets": [{"set_name": "Demo Set", "set_code": f"DEM-EN00{n}", "set_rarity": "Ultra Rare", "set_price": f"{n}.50", "variant_id": f"v{n}"}
                  for n in (1, 2)],
    "card_images": [{"id": 1001, "image_url": "", "image_url_small": ""}],
    "card_prices": [{"cardmarket_price": "0.80", "tcgplayer_price": "0.90"}],
})


@pytest.fixture
def prices(server, monkeypatch):  # noqa: F811
    audit.set_directory(str(server.tmp / "audit"))
    history = PriceHistoryStore(path=str(server.tmp / "prices" / "price_history.json"), legacy_daily_path=str(server.tmp / "no1"),
                                legacy_offers_path=str(server.tmp / "no2"))
    monkeypatch.setattr(pricing_service, "history", history)
    monkeypatch.setattr(pricing_service, "_resolver", None)
    history.add_listener(pricing_service._invalidate_views)
    pricing_service._invalidate_views()

    async def load(*_args, **_kwargs):
        return [CARD]

    monkeypatch.setattr(ygo_service, "load_card_database", load)
    monkeypatch.setattr(ygo_service, "_cards_cache", {"en": [CARD]})
    for name in ("_cards_by_id", "_variants_by_exact_set_code", "_variants_by_format_safe_set_code", "_cards_by_passcode", "_cards_by_normalized_name"):
        monkeypatch.setattr(ygo_service, name, {})  # an earlier test file may have filled them from its own cards
    client = server.browser()
    client.headers.update(WEB)
    yield SimpleNamespace(client=client, history=history, server=server, folder=server.tmp / "prices" / "imports")
    pricing_service._invalidate_views()
    audit.set_directory(None)


def guide(*rows, **more):
    return json.dumps({"createdAt": "2026-12-01T01:00:00+0100", "priceGuides": list(rows), **more}).encode()


def row(code, price, **more):
    return {"name": "Demo Dragon", "set_code": code, "rarity": "Ultra Rare", "trend": price, **more}


def send(client, *files, **fields):
    return client.post(URL, files=[("file", file) for file in files], data=fields)


def points(history):
    return {key: [(p["t"], p["p"]) for p in series["points"]] for key, series in history.series().items() if series["points"]}


def test_a_price_guide_is_imported_and_taken_back(prices):
    prices.history.add_points([{"subject": {"kind": "variant", "card_id": "1001", "variant_id": "v1"}, "source": "cardmarket-priceguide",
                                "currency": "EUR", "price": 3, "observed_at": "2026-12-01"}])
    before = points(prices.history)
    done = send(prices.client, ("guide.json", guide(row("DEM-EN001", 4), row("DEM-EN002", 5), row("XXX-EN009", 6, name="Nobody"))))
    assert done.status_code == 200, done.text
    body = done.json()
    assert (body["saved"], body["left_out"]) == (2, 1)
    assert body["left_out_rows"][0]["name"] == "Nobody" and body["left_out_rows"][0]["reason"]
    assert sorted(p for ps in points(prices.history).values() for p in ps) == [("2026-12-01", 4), ("2026-12-01", 5)]
    [entry] = prices.client.get(URL).json()
    assert (entry["id"], entry["name"], entry["prices"], entry["undone_at"]) == (body["id"], "guide.json", 2, None)

    again = send(prices.client, ("guide.json", guide(row("DEM-EN001", 4))))
    assert (again.json()["id"], again.json()["saved"], again.json()["unchanged"]) == (None, 0, 1)

    undone = prices.client.post(f"{URL}/{body['id']}/undo").json()
    assert undone["kept"] == 0 and undone["undone_at"]
    assert points(prices.history) == before
    assert prices.client.post(f"{URL}/{body['id']}/undo").json()["undone_at"] == undone["undone_at"]
    actions = [(one["action"], one["summary"]) for one in audit.query(entity_type="price")["items"]]
    assert actions[:2] == [("undo", "Undone: prices from guide.json"), ("update", "Prices from guide.json")]


def test_undo_leaves_what_changed_since(prices):
    done = send(prices.client, ("guide.json", guide(row("DEM-EN001", 4), row("DEM-EN002", 5)))).json()
    send(prices.client, ("later.json", guide(row("DEM-EN001", 9))))
    first = prices.client.post(f"{URL}/{done['id']}/undo").json()
    assert (first["kept"], first["undone_at"]) == (1, None)
    assert [p for ps in points(prices.history).values() for p in ps] == [("2026-12-01", 9)]


def test_two_imports_can_be_undone_in_any_order(prices):
    first = send(prices.client, ("a.json", guide(row("DEM-EN001", 4)))).json()
    second = send(prices.client, ("b.json", guide(row("DEM-EN001", 9)))).json()
    assert prices.client.post(f"{URL}/{first['id']}/undo").json()["undone_at"] is None
    assert prices.client.post(f"{URL}/{second['id']}/undo").json()["undone_at"]
    assert points(prices.history) != {}
    assert prices.client.post(f"{URL}/{first['id']}/undo").json()["undone_at"]
    assert points(prices.history) == {}


def test_keeping_the_prices_of_the_day_and_choosing_the_day(prices):
    send(prices.client, ("a.json", guide(row("DEM-EN001", 4))), day="2026-11-05")
    kept = send(prices.client, ("a.json", guide(row("DEM-EN001", 8), row("DEM-EN002", 5))), day="2026-11-05", overwrite="false").json()
    assert (kept["saved"], kept["unchanged"]) == (1, 1)
    assert {p for ps in points(prices.history).values() for p in ps} == {("2026-11-05", 4), ("2026-11-05", 5)}
    assert send(prices.client, ("a.json", guide(row("DEM-EN001", 4))), day="2999-01-01").status_code == 422
    assert send(prices.client, ("a.json", guide(row("DEM-EN001", 4))), overwrite="perhaps").status_code == 422


def test_the_product_list_is_recognised_whatever_its_place(prices):
    products = json.dumps({"version": 1, "products": [{"idProduct": 7, "name": "Demo Dragon (V.1 - Ultra Rare)", "set_code": "DEM-EN001"}]}).encode()
    numbers = guide({"idProduct": 7, "trend": 2.25})
    assert send(prices.client, ("p.json", products)).json()["detail"].endswith("Add the price guide, too.")
    done = send(prices.client, ("p.json", products), ("g.json", numbers))
    assert done.json()["saved"] == 1, done.text


def saved(prices):
    return [p for ps in points(prices.history).values() for p in ps]


@pytest.mark.parametrize("name, content, reason", [
    ("a.csv", "Name,Set Code,Rarity,Price\nDemo Dragon,DEM-EN001,Ultra Rare,$7.77\n", "In US dollars, not in euros"),
    ("a.csv", "Name,Set Code,Rarity,Price,Currency\nDemo Dragon,DEM-EN001,Ultra Rare,7.77,USD\n", "In US dollars, not in euros"),
    ("a.csv", "Name;Set Code;Rarity;Price (USD)\nDemo Dragon;DEM-EN001;Ultra Rare;7.77\n", "In US dollars, not in euros"),
    ("a.csv", "Name;Set Code;Rarity;Price\nDemo Dragon;DEM-EN001;Ultra Rare;£7.77\n", "In pounds, not in euros"),
    ("a.json", json.dumps({"currency": "CHF", "prices": [{"name": "Demo Dragon", "set_code": "DEM-EN001", "rarity": "Ultra Rare", "price": 7}]}), "In Swiss francs, not in euros"),
    ("a.json", json.dumps({"priceGuides": [{**row("DEM-EN001", 7), "currency": "USD"}]}), "In US dollars, not in euros"),
])
@pytest.mark.parametrize("said", [{}, {"currency": "EUR"}])
def test_no_other_currency_becomes_euros_whatever_is_said(prices, name, content, reason, said):
    answer = send(prices.client, (name, content.encode()), **said)
    assert answer.status_code == 422 and answer.json()["detail"] == reason + "."
    assert saved(prices) == []


def test_the_euro_column_beside_a_dollar_column_is_used(prices):
    table = b"Name,Set Code,Rarity,Price USD,Price EUR\nDemo Dragon,DEM-EN001,Ultra Rare,7.77,6.66\n"
    assert send(prices.client, ("a.csv", table)).json()["saved"] == 1
    assert [price for _, price in saved(prices)] == [6.66]
    other = table.replace(b"Price USD,Price EUR", "Währung,Price".encode()).replace(b"7.77,6.66", b"US Dollar,5.55")
    assert send(prices.client, ("a.csv", other), currency="EUR").json()["detail"] == "In US dollars, not in euros."


def test_the_question_for_the_currency_names_the_columns(prices):
    table = b"Name,Set Code,Rarity,Price,Geld\nDemo Dragon,DEM-EN001,Ultra Rare,7.77,USD\n"
    asked = send(prices.client, ("a.csv", table)).json()
    assert asked["code"] == "currency_unknown" and asked["detail"].endswith("Its columns: Name, Set Code, Rarity, Price, Geld.")


def test_a_table_with_one_endless_cell_is_refused_in_words(prices):
    answer = send(prices.client, ("a.csv", b"Name,Price\n" + b"x" * 300_000 + b",1\n"))
    assert (answer.status_code, answer.json()["detail"]) == (422, "This is not a price file OpenYuGi knows.")


def test_without_a_currency_a_person_is_asked(prices):
    plain = ("a.csv", b"Name,Set Code,Rarity,Price\nDemo Dragon,DEM-EN001,Ultra Rare,7.77\n")
    asked = send(prices.client, ("guide.json", guide(row("DEM-EN002", 5))), plain)
    assert (asked.status_code, asked.json()["code"], asked.json()["field"]) == (422, "currency_unknown", "currency")
    assert saved(prices) == []
    assert send(prices.client, plain, currency="USD").status_code == 422
    assert send(prices.client, plain, currency="EUR").json()["saved"] == 1
    with_sign = plain[0], plain[1].replace(b"7.77", "\"8,88 €\"".encode())
    assert send(prices.client, with_sign).json()["saved"] == 1
    assert [price for _, price in saved(prices)] == [8.88]


def test_a_date_that_can_be_read_in_two_ways_is_asked(prices):
    unclear = json.dumps({"createdAt": "12/01/2026", "priceGuides": [row("DEM-EN001", 4)]}).encode()
    column = b"Name,Set Code,Rarity,Price,Date\nDemo Dragon,DEM-EN001,Ultra Rare,7 EUR,12/01/2026\nDemo Dragon,DEM-EN002,Ultra Rare,8 EUR,2026-11-30\n"
    for file in (("a.json", unclear), ("a.csv", column)):
        asked = send(prices.client, file)
        assert (asked.status_code, asked.json()["code"], asked.json()["field"]) == (422, "day_unknown", "day") and "12/01/2026" in asked.json()["detail"]
        assert saved(prices) == []
    assert send(prices.client, ("a.json", unclear), day="2026-12-01").json()["saved"] == 1
    assert send(prices.client, ("a.csv", column.replace(b"12/01/2026", b"01.12.2026"))).json()["saved"] == 2
    assert sorted(saved(prices)) == [("2026-11-30", 8), ("2026-12-01", 7)]


@pytest.mark.parametrize("encoding", ["utf-8-sig", "cp1252", "utf-16"])
def test_a_table_as_excel_saves_it(prices, encoding):
    table = "Name;Set Code;Rarity;Price\nDémo;DEM-EN001;Ultra Rare;7,50 €\n".encode(encoding)
    assert send(prices.client, ("a.csv", table)).json()["saved"] == 1


def test_a_printing_that_does_not_exist_is_not_saved(prices):
    rows = [{"card_id": card, "variant_id": variant, "trend": 3} for card, variant in ((424242, "nonsense"), ("../../x", "v1"), (1001, "v9"), (1001, "v1"))]
    done = send(prices.client, ("a.json", guide(*rows))).json()
    assert (done["saved"], done["left_out"]) == (1, 3)
    assert {one["reason"] for one in done["left_out_rows"]} == {"This printing is not in the card database"}


def test_reasons_are_words_for_people(prices):
    done = send(prices.client, ("a.csv", b"Name,Set Code,Rarity,Price,Date\nDemo Dragon,DEM-EN001,Ultra Rare,7 EUR,2999-01-01\n"
                                         b"Demo Dragon,DEM-EN002,Ultra Rare,99999999 EUR,2026-12-01\nDemo Dragon,DEM-EN009,Ultra Rare,1 EUR,2026-12-01\n")).json()
    assert (done["saved"], done["unchanged"], done["left_out"]) == (0, 0, 3)
    assert {one["reason"] for one in done["left_out_rows"]} == {
        "Its day is in the future", "The price is too high", "The card has no printing with this set code"}
    assert {one["name"] for one in done["left_out_rows"]} == {"Demo Dragon"}


def test_cardmarkets_own_files_use_the_links_of_the_nightly_update(prices, monkeypatch):
    numbers = guide({"idProduct": 71, "trend": 2.25}, {"idProduct": 72, "trend": 3.25})
    names = json.dumps({"products": [{"idProduct": 71, "name": "Demo Dragon"}, {"idProduct": 72, "name": "Demo Dragon"}]}).encode()
    monkeypatch.setattr(updates.price_book, "printings_by_product", lambda _cards: {})
    assert "list of products" in send(prices.client, ("g.json", numbers)).json()["detail"]
    assert send(prices.client, ("g.json", numbers), ("p.json", names)).json()["detail"] == "The list does not say which printing it is."
    monkeypatch.setattr(updates.price_book, "printings_by_product", lambda _cards: {71: [CardRef(1001, "DEM-EN001", "Ultra Rare", None, "v1")]})
    done = send(prices.client, ("g.json", numbers)).json()
    assert (done["saved"], done["left_out"]) == (1, 1) and [price for _, price in saved(prices)] == [2.25]


EVIL = {
    "a chart that never ends": "var myLineChart" * 600 + "new Chart(a,{" * 1500,
    "rows in rows": '<div class="article-row">' * 3000 + "x",
    "brackets in the title": f"<title>{'(' * 200_000}</title>",
    "a comment that never ends": "<!--" * 100_000,
    "a tag that never ends": "<a " * 100_000,
}


@pytest.mark.parametrize("page", EVIL.values(), ids=EVIL.keys())
def test_a_page_made_to_keep_the_server_busy(prices, monkeypatch, page):
    """The server goes on: another thread is never kept waiting, and the import ends in time."""
    monkeypatch.setattr(price_page, "PAGE_SECONDS", 4.0)
    longest, end = 0.0, threading.Event()

    def beat():
        nonlocal longest
        last = time.monotonic()
        while not end.wait(0.01):
            now = time.monotonic()
            longest, last = max(longest, now - last), now

    beating = threading.Thread(target=beat)
    beating.start()
    started = time.monotonic()
    answer = send(prices.client, ("page.html", page.encode()), ("good.html", PAGE.encode()))
    took = time.monotonic() - started
    end.set()
    beating.join()
    assert answer.status_code == 200 and answer.json()["saved"] == 3
    assert took < 8 and longest < 1


def test_the_packaged_app_reads_pages_by_starting_itself(monkeypatch):
    page = PAGE.encode()
    done = subprocess.run([sys.executable, str(Path(price_page.__file__).parents[2] / "main.py"), price_page.READ_PAGE], input=len(page).to_bytes(8, "big") + page, capture_output=True, check=True)
    assert json.loads(done.stdout)["prices"] == [["01.12.2026", 1.5], ["02.12.2026", 2.5]]
    started = []
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(subprocess, "Popen", lambda command, **_: started.append(command) or (_ for _ in ()).throw(OSError()))
    with pytest.raises(price_page.Unreadable), price_page.PageReader() as reader:
        reader.parse(PAGE)
    assert started == [[sys.executable, "--read-price-page"]]
    with pytest.raises(price_page.Unreadable, match="parts"), price_page.PageReader() as reader:
        reader.parse("<a>" * 300_000)


def test_ordinary_pages_are_read_as_before():
    rows = "".join(f'<div class="article-row"><span class="seller-name"><a>S{n}</a></span><div class="price-container"><span class="color-primary">1.234,56 €</span></div></div>' for n in range(3))
    page = f"<!-- saved from url=(0056)https://www.cardmarket.com/en/x -->{PAGE.replace('</body>', rows + '</body>')}"
    found = price_page.parse(page)
    assert found["prices"] == [("01.12.2026", 1.5), ("02.12.2026", 2.5)]
    assert [one["price"] for one in found["offers"]] == [1.2, 1234.56, 1234.56, 1234.56]
    assert found["card_info"] == {"title": "Demo Dragon", "number": "DEM-EN001", "rarity": "Ultra Rare", "url": "https://www.cardmarket.com/en/x"}
    assert price_page.parse(PAGE.replace("1,20 €", "$1.20"))["offers"] == []


PAGE = """<html><head><title>Demo Dragon</title></head><body><script>var myLineChart = new Chart(ctx,{"labels":["01.12.2026","02.12.2026"],
"data":[1.5,2.5]});</script><dl class="labeled"><dt>Number</dt><dd>DEM-EN001</dd><dt>Rarity</dt><dd>Ultra Rare</dd></dl>
<div class="article-row"><span class="seller-name"><a>Nobody</a></span><div class="price-container"><span class="color-primary">1,20 €</span></div></div>
</body></html>"""


def test_a_saved_page_has_prices_and_offers_and_one_bad_file_does_not_stop_the_others(prices):
    done = send(prices.client, ("page.html", PAGE.encode()), ("notes.txt", b"hello"), ("bad.json", b'{"x": 1}'))
    assert done.status_code == 200, done.text
    assert done.json()["saved"] == 3
    assert [bool(file["problem"]) for file in done.json()["files"]] == [False, True, True]
    only = send(prices.client, ("page.html", PAGE.encode()), daily="false", day="2026-12-03").json()
    assert only["saved"] == 1
    prices.client.post(f"{URL}/{done.json()['id']}/undo")
    prices.client.post(f"{URL}/{only['id']}/undo")
    assert points(prices.history) == {}


@pytest.mark.parametrize("name, content", [
    ("a.json", b"\xff\xfe"), ("a.json", b"[1, 2]"), ("a.json", b"{" * 5000), ("a.json", b'{"priceGuides": [{"trend": 1, "name": {"a": 1}}]}'),
    ("a.csv", b""), ("a.csv", b"\x00\x01"), ("a.html", b"<html>"), ("a.exe", b"MZ"), ("a.json", b"[" * 200_000),
])
def test_any_content_is_refused_with_a_sentence(prices, name, content):
    answer = send(prices.client, (name, content))
    assert answer.status_code == 422, answer.text
    assert answer.json()["code"] == "nothing_imported"
    assert points(prices.history) == {} and prices.client.get(URL).json() == []


LINK = "https://www.cardmarket.com/en/YuGiOh/Products/Singles/Demo-Set/Demo-Dragon"


@pytest.fixture
def links(monkeypatch):
    kept = []

    async def keep(found, language="en"):
        kept.extend(found)

    monkeypatch.setattr(ygo_service, "set_variant_cardmarket_urls", keep)
    return kept


@pytest.mark.parametrize("address, kept", [
    (LINK, True), ("http://www.cardmarket.com/x", False), ("https://cardmarket.com.evil.example/x", False), ("https://a:b@www.cardmarket.com/x", False),
])
def test_the_link_of_a_saved_page_goes_into_the_catalog(prices, links, address, kept):
    assert send(prices.client, ("page.html", f"<!-- saved from url=(0056){address} -->{PAGE}".encode())).json()["saved"] == 3
    assert links == ([("1001", "v1", LINK)] if kept else [])


def run_pages(monkeypatch, fetch, links=(LINK + "/1", LINK + "/2")):
    card = CARD.model_copy(deep=True)
    for one, link in zip(card.card_sets, links):
        one.cardmarket_url = link

    async def load(*_args, **_kwargs):
        return [card]

    monkeypatch.setattr(ygo_service, "load_card_database", load)
    monkeypatch.setattr(public_file, "fetch", fetch)
    monkeypatch.setattr(price_pages, "PAUSE_SECONDS", (0, 0))
    job = JobRun(price_pages.KIND, "Cardmarket pages")
    for _ in price_pages._work(job):
        pass
    return job


def test_the_linked_pages_are_loaded_one_by_one_unless_their_price_is_fresh(prices, monkeypatch):
    asked = []

    async def fetch(address):
        asked.append(address)
        day = date.today().strftime("%d.%m.%Y")
        return public_file.PublicFile(PAGE.replace("02.12.2026", day).encode(), address)

    assert dict(run_pages(monkeypatch, fetch).counts) == {"loaded": 2}
    assert asked == [LINK + "/1", LINK + "/2"]
    assert dict(run_pages(monkeypatch, fetch).counts) == {"fresh": 2} and len(asked) == 2
    said = prices.client.get(f"{URL}/pages").json()  # of the last run only
    assert said["loaded"] == {"count": 0, "pages": []} == said["failed"]
    assert said["fresh"]["count"] == 2 and said["fresh"]["pages"][0] == {
        "name": "Demo Dragon", "set_code": "DEM-EN001", "rarity": "Ultra Rare", "reason": f"Last price {date.today().isoformat()}"}


def test_a_site_that_refuses_is_not_asked_for_the_next_page(prices, monkeypatch):
    asked = []

    async def fetch(address):
        asked.append(address)
        raise public_file.NotFetched("This site refuses programs.", refused=True)

    with pytest.raises(RuntimeError, match="refuses programs"):
        run_pages(monkeypatch, fetch)
    assert len(asked) == 1
    with pytest.raises(RuntimeError):
        run_pages(monkeypatch, fetch)
    assert asked == [LINK + "/1", LINK + "/2"]  # the next run goes on after the last page tried
    failed = prices.client.get(f"{URL}/pages").json()["failed"]
    assert failed["count"] == 1 and failed["pages"][0]["reason"] == "This site refuses programs."


def test_dead_links_never_end_the_run_and_are_named(prices, monkeypatch):
    asked = []

    async def fetch(address):
        asked.append(address)
        if address.endswith("/1"):
            raise public_file.NotFetched("The website answered with an error (404).")
        return public_file.PublicFile(b"<html>nothing</html>" if len(asked) < 3 else PAGE.encode(), address)

    assert dict(run_pages(monkeypatch, fetch).counts) == {"failed": 2}
    assert dict(run_pages(monkeypatch, fetch).counts) == {"failed": 1, "loaded": 1} and len(asked) == 4
    said = prices.client.get(f"{URL}/pages").json()
    assert said["failed"] == {"count": 1, "pages": [
        {"name": "Demo Dragon", "set_code": "DEM-EN001", "rarity": "Ultra Rare", "reason": "The website answered with an error (404)."}]}
    assert said["loaded"]["count"] == 1 and "new price" in said["loaded"]["pages"][0]["reason"]


def test_more_dead_links_than_one_would_think(prices, monkeypatch):
    many = [(str(n), f"v{n}", f"{LINK}/{n}") for n in range(20, 40)]
    monkeypatch.setattr(price_pages, "linked", lambda _cards: many)

    async def fetch(address):
        if int(address.rsplit("/", 1)[1]) < 39:
            raise public_file.NotFetched("The website answered with an error (404).")
        return public_file.PublicFile(PAGE.encode(), address)

    assert dict(run_pages(monkeypatch, fetch).counts) == {"failed": 19, "loaded": 1}


def test_loading_pages_needs_a_link_and_the_right_to_write(prices):
    assert prices.client.get(f"{URL}/pages").json() == {"pages": 0, **{result: {"count": 0, "pages": []} for result in ("failed", "loaded", "fresh")}}
    assert prices.client.post(f"{URL}/pages").json()["code"] == "nothing_to_do"
    assert prices.server.browser(signed_in=False).post(f"{URL}/pages", headers=prices.server.bearer("read")).status_code == 403


def test_prices_of_the_card_database(prices):
    done = prices.client.post(f"{URL}/ygoprodeck", json={"day": "2026-12-02"}).json()
    assert done["saved"] == 4  # two of the card, one of each printing
    prices.client.post(f"{URL}/{done['id']}/undo")
    assert points(prices.history) == {}


def test_a_lost_answer_is_repeated_and_a_killed_server_leaves_no_doubt(prices, monkeypatch):
    once = {"Idempotency-Key": "price-import-1"}
    first, second = (prices.client.post(URL, files={"file": ("a.json", guide(row("DEM-EN001", 4)))}, headers=once) for _ in range(2))
    assert first.json() == second.json() and second.headers["Idempotency-Replayed"] == "true"

    write = prices.history._write
    monkeypatch.setattr(price_import, "_finish", lambda *_: None)  # killed after the prices were written
    send(prices.client, ("after.json", guide(row("DEM-EN001", 5))))
    monkeypatch.setattr(prices.history, "_write", lambda _doc: (_ for _ in ()).throw(KeyError("killed")))  # and before
    with pytest.raises(KeyError):
        price_import.import_files([price_import.PriceFile("before.json", guide(row("DEM-EN001", 6)))], ygo_service)
    monkeypatch.setattr(prices.history, "_write", write)
    prices.history.reload()
    assert [one["name"] for one in prices.client.get(URL).json()] == ["after.json", "a.json"]
    assert len(list(prices.folder.iterdir())) == 4


def test_only_the_last_imports_are_kept(prices):
    for number in range(price_import.KEEP + 3):
        send(prices.client, (f"{number}.json", guide(row("DEM-EN001", 1 + number))))
    kept = prices.client.get(URL).json()
    assert len(kept) == price_import.KEEP and kept[0]["name"] == f"{price_import.KEEP + 2}.json"


def test_a_full_disk_changes_nothing(prices, monkeypatch):
    monkeypatch.setattr(price_import, "_write", lambda *_: (_ for _ in ()).throw(OSError(28, "No space left on device")))
    assert send(prices.client, ("a.json", guide(row("DEM-EN001", 4)))).status_code == 507
    assert points(prices.history) == {}


def test_who_may_and_unknown_ids(prices):
    client = prices.server.browser(signed_in=False)
    read, write = prices.server.bearer("read"), prices.server.bearer("write")
    for path in ("", "/address", "/ygoprodeck", "/" + "a" * 32 + "/undo"):
        assert client.post(URL + path, headers=read).status_code == 403
        assert client.post(URL + path).status_code == 401
    assert client.get(URL, headers=read).status_code == 200
    assert client.post(f"{URL}/{'a' * 32}/undo", headers=write).status_code == 404
    assert client.post(f"{URL}/..%2F..%2Fprice_history/undo", headers=write).status_code == 404
    with price_import._one_at_a_time:
        assert client.post(URL, files={"file": ("a.json", guide(row("DEM-EN001", 4)))}, headers=write).json()["code"] == "import_running"


# --------------------------------------------------------------------------- the address


@pytest.fixture
def site(monkeypatch, tmp_path):
    """A website on this machine that counts as public here."""
    monkeypatch.setattr(remote_picture, "is_public", lambda address: address == "127.0.0.1")
    noted = {}
    monkeypatch.setattr(public_file, "refused_until", lambda url: noted.get(public_file.site_of(url)))
    monkeypatch.setattr(public_file, "remember_refusal", lambda url, status: noted.update({public_file.site_of(url): "tomorrow"}))
    return SimpleNamespace(noted=noted, asked=[])


def fetch_from(site, answer, path="/file"):
    """What the app gets from a site that answers with ``answer(request)``."""
    async def run():
        async def handler(request):
            site.asked.append(request)
            return await answer(request)

        app = web.Application()
        app.router.add_get("/{tail:.*}", handler)
        runner = web.AppRunner(app, shutdown_timeout=0.1)
        await runner.setup()
        listener = web.TCPSite(runner, "127.0.0.1", 0)
        await listener.start()
        port = listener._server.sockets[0].getsockname()[1]
        try:
            return await public_file.fetch(f"http://127.0.0.1:{port}{path}")
        finally:
            await runner.cleanup()

    return asyncio.run(run())


async def _text(_request):
    return web.Response(text="name;price")


def test_a_file_from_a_public_address(site):
    assert fetch_from(site, _text).content == b"name;price"
    assert site.asked[0].headers["User-Agent"].startswith("OpenYuGi")


@pytest.mark.parametrize("target", ["http://10.0.0.1/x", "http://[::1]/x", "http://169.254.169.254/latest", "file:///etc/hosts", "http://a:b@127.0.0.1/x"])
def test_a_redirect_to_a_private_address_is_not_followed(site, target):
    async def away(_request):
        return web.Response(status=302, headers={"Location": target})

    with pytest.raises(public_file.NotFetched):
        fetch_from(site, away)
    assert len(site.asked) == 1


def test_too_large_too_slow_too_far_and_refused(site, monkeypatch):
    monkeypatch.setattr(public_file, "MAX_BYTES", 1000)

    async def large(request):
        response = web.StreamResponse()  # says nothing about its size
        await response.prepare(request)
        for _ in range(100):
            await response.write(b"x" * 1000)
        return response

    with pytest.raises(public_file.NotFetched, match="larger"):
        fetch_from(site, large)

    async def around(_request):
        return web.Response(status=302, headers={"Location": "/again"})

    with pytest.raises(public_file.NotFetched, match="too many"):
        fetch_from(site, around)

    monkeypatch.setattr(public_file, "TIMEOUT_SECONDS", 0.3)

    async def slow(_request):
        await asyncio.sleep(2)

    with pytest.raises(public_file.NotFetched, match="too long"):
        fetch_from(site, slow)

    async def no(_request):
        return web.Response(status=403)

    with pytest.raises(public_file.NotFetched) as refused:
        fetch_from(site, no)
    assert refused.value.refused and site.noted
    asked = len(site.asked)
    with pytest.raises(public_file.NotFetched, match="tomorrow"):
        fetch_from(site, no)
    assert len(site.asked) == asked


@pytest.mark.parametrize("address", ["http://127.0.0.1:8080/", "http://localhost/x", "http://[::1]/", "http://192.168.1.1/a.json", "http://2130706433/",
                                     "ftp://example.com/a", "/etc/passwd", "http://"])
def test_private_addresses_are_refused_by_the_route(prices, address):
    answer = prices.client.post(f"{URL}/address", json={"address": address.ljust(8)})
    assert answer.status_code == 422 and answer.json()["code"] == "not_fetched" and answer.json()["field"] == "address"


def test_the_route_reads_what_it_got(prices, monkeypatch):
    async def fetch(_address):
        return public_file.PublicFile(PAGE.encode(), "https://shop.example/page")

    monkeypatch.setattr(public_file, "fetch", fetch)
    done = prices.client.post(f"{URL}/address", json={"address": "https://shop.example/page", "offers": False}).json()
    assert done["saved"] == 2
    assert prices.client.get(URL).json()[0]["name"] == "shop.example"


IMPORT_ROUTES = {
    ("GET", "/api/v1/prices/imports"),
    ("POST", "/api/v1/prices/imports"),
    ("POST", "/api/v1/prices/imports/address"),
    ("GET", "/api/v1/prices/imports/pages"),
    ("POST", "/api/v1/prices/imports/pages"),
    ("POST", "/api/v1/prices/imports/ygoprodeck"),
    ("POST", "/api/v1/prices/imports/{import_id}/undo"),
}


def test_a_reading_key_changes_no_prices(prices):
    for method, path in IMPORT_ROUTES:
        answer = prices.server.browser(signed_in=False).request(method, path, headers=prices.server.bearer("read"))
        assert answer.status_code == (200 if method == "GET" else 403), (method, path)
