"""Prices from files, an address or the card database: saved in one write, taken back exactly, nothing private asked."""

import asyncio
import json
from types import SimpleNamespace

import pytest
from aiohttp import web

from src.core.audit import audit
from src.core.models import ApiCard
from src.services import price_import, public_file, remote_picture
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

    async def load(*_args, **_kwargs):
        return [CARD]

    monkeypatch.setattr(ygo_service, "load_card_database", load)
    monkeypatch.setattr(ygo_service, "_cards_cache", {"en": [CARD]})
    client = server.browser()
    client.headers.update(WEB)
    yield SimpleNamespace(client=client, history=history, server=server, folder=server.tmp / "prices" / "imports")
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
    assert prices.client.post(f"{URL}/{done['id']}/undo").json()["kept"] == 1
    assert [p for ps in points(prices.history).values() for p in ps] == [("2026-12-01", 9)]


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
