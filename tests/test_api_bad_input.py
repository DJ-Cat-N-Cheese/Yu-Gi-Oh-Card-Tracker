"""Input that the server cannot take is refused with a clear answer; a damaged file is named (tester T5)."""

import pytest

from tests.test_mcp_server import _calls, _error, app_env, run  # noqa: F401 (fixtures)
from tests.test_purchases_prices_api import api, auth, stores  # noqa: F401


def orders(api):
    return api.client.get("/api/v1/purchases", headers=auth(api.keys["read"])).json()["orders"]


@pytest.mark.parametrize("body", [{}, {"bogus": 1}, {"selr": "x"}, {"notes": "n"}, {"platform": "trade", "items": []},
                                  {"seller": "  "}, {"seller": "x", "sent": 1},
                                  {"items": [{"card_id": 1, "set_code": "AAA-EN001", "pric": 3}]}])
def test_an_order_that_says_nothing_or_something_unknown_is_not_recorded(api, body):
    r = api.client.post("/api/v1/purchases", json=body, headers=auth(api.keys["write"]))
    assert r.status_code == 422, r.text
    assert orders(api) == []


@pytest.mark.parametrize("body", [{"seller": "Fictional Cards"}, {"total": 0}, {"shipping": 1.5},
                                  {"items": [{"card_id": 1, "set_code": "AAA-EN001"}]}])
def test_an_order_with_items_an_amount_or_a_seller_is_recorded(api, body):
    w = auth(api.keys["write"])
    made = api.client.post("/api/v1/purchases", json=body, headers=w)
    assert made.status_code == 201, made.text
    again = {key: value for key, value in made.json().items() if key not in ("warnings", "operation_id", "undo_id", "replayed")}
    r = api.client.put(f"/api/v1/purchases/{again['id']}", json=again, headers=w)  # what was answered goes back
    assert r.status_code == 200, r.text


def test_replacing_an_order_without_its_items_does_not_take_them_off(api):
    w = auth(api.keys["write"])
    made = api.client.post("/api/v1/purchases", json={"seller": "x", "items": [{"card_id": 1}]}, headers=w).json()
    r = api.client.put(f"/api/v1/purchases/{made['id']}", json={"seller": "y"}, headers=w)
    assert r.status_code == 422 and "items" in r.text
    assert len(orders(api)[0]["items"]) == 1
    assert api.client.put(f"/api/v1/purchases/{made['id']}", json={"seller": "y", "items": []}, headers=w).status_code == 200


@pytest.mark.parametrize("path", ["/api/v1/purchases?since=2026-13-45", "/api/v1/purchases?until=garbage",
                                  "/api/v1/purchases/summary?since=zzz"])
def test_an_unreadable_date_is_not_answered_with_nothing(api, path):
    assert api.client.get(path, headers=auth(api.keys["read"])).status_code == 422


@pytest.mark.parametrize("number", ["NaN", "Infinity", "-Infinity", "1e999"])
def test_a_number_that_cannot_be_used_is_refused(api, number):
    r = api.client.post("/api/v1/purchases", content=f'{{"seller": {number}}}',
                        headers={**auth(api.keys["write"]), "Content-Type": "application/json"})
    assert r.status_code == 422, r.text


def test_half_a_character_in_a_suggestion_request_is_refused(api):
    body = '{"cards": [{"card": {"card_id": 1, "set_code": "AAA-EN001", "rarity": "Common"}, "source_ref": "a\\ud800"}]}'
    r = api.client.post("/api/v1/openings/suggest", content=body,
                        headers={**auth(api.keys["write"]), "Content-Type": "application/json"})
    assert r.status_code == 422, r.text


@pytest.mark.parametrize("content", ["[1, 2]", "null", '"text"', "5", "{cut"])
def test_a_collection_file_that_holds_no_collection_is_a_damaged_file(app_env, content):  # noqa: F811
    (app_env.tmp / "collections" / "main.json").write_text(content)

    async def get(path):
        import httpx

        import main

        transport = httpx.ASGITransport(app=main.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            return await client.get(f"/api/v1{path}", headers=auth(app_env.keys["read"]))

    for path in ("/collections/main.json", "/collections/main.json/compact", "/collections/main.json/storage"):
        r = run(get(path))
        assert r.status_code == 400, (path, r.status_code, r.text)
    for path in ("/collections/main.json/value-history", "/sealed/old-storages"):  # what else they show stays readable
        assert run(get(path)).status_code == 200, path
    assert (app_env.tmp / "collections" / "main.json").read_text() == content


@pytest.mark.parametrize("call", [("purchases_record", {"order": {}}), ("purchases_record", {"order": {"selr": "x"}}),
                                  ("purchases_list", {"params": {"since": "garbage"}})])
def test_an_assistant_is_told_in_words(app_env, call):  # noqa: F811
    said = _error(run(_calls(app_env.api("write"), call))[0])
    assert ("seller" in said) or ("selr" in said) or ("since" in said), said
