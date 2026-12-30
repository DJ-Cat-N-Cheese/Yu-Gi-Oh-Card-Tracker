"""Input that the server cannot take is refused with a clear answer; a damaged file is named (tester T5)."""

import pytest

from tests.test_mcp_server import _calls, _data, _error, app_env, run  # noqa: F401 (fixtures)
from tests.test_purchases_prices_api import api, auth, stores  # noqa: F401


def orders(api):
    return api.client.get("/api/v1/purchases", headers=auth(api.keys["read"])).json()["orders"]


@pytest.mark.parametrize("body", [{}, {"bogus": 1}, {"selr": "x"}, {"notes": "  "}, {"platform": "trade", "items": []},
                                  {"seller": "  "}, {"external_order_id": " "}, {"seller": "x", "sent": 1},
                                  {"items": [{"card_id": 1, "set_code": "AAA-EN001", "pric": 3}]}])
def test_an_order_that_says_nothing_or_something_unknown_is_not_recorded(api, body):
    r = api.client.post("/api/v1/purchases", json=body, headers=auth(api.keys["write"]))
    assert r.status_code == 422, r.text
    assert orders(api) == []


@pytest.mark.parametrize("body", [{"seller": "Fictional Cards"}, {"total": 0}, {"shipping": 1.5},
                                  {"external_order_id": "A-1"}, {"notes": "Parcel from the fair"},
                                  {"items": [{"card_id": 1, "set_code": "AAA-EN001"}]}])
def test_an_order_that_says_something_is_recorded(api, body):
    w = auth(api.keys["write"])
    made = api.client.post("/api/v1/purchases", json=body, headers=w)
    assert made.status_code == 201, made.text
    path = f"/api/v1/purchases/{made.json()['id']}"
    changed = api.client.put(path, json=made.json(), headers=w)  # what was answered goes back, of the POST and of the PUT
    assert changed.status_code == 200, changed.text
    for answer in (changed.json(), api.client.get(path, headers=w).json()):
        r = api.client.put(path, json=answer, headers=w)
        assert r.status_code == 200, r.text
    assert api.client.put(path, json={**made.json(), "warned": []}, headers=w).status_code == 422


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


def test_a_damaged_preferences_file_is_kept_before_it_is_written_over(tmp_path, monkeypatch):
    from src.core import persistence as persistence_module
    from src.services import preferences

    monkeypatch.setattr(persistence_module, "DATA_DIR", str(tmp_path))
    (tmp_path / "preferences.json").write_text('{"collection": "main.js')
    preferences.update_preferences({"choices": {"a": "b"}})
    kept = [p for p in tmp_path.iterdir() if p.name.startswith("preferences.damaged-")]
    assert [p.read_text() for p in kept] == ['{"collection": "main.js']
    preferences.update_preferences({"choices": {"c": "d"}})
    assert len([p for p in tmp_path.iterdir() if p.name.startswith("preferences.damaged-")]) == 1


@pytest.mark.parametrize("body", [{"atk": 10**30}, {"def": 10**30}, {"atk": True}, {"level": False}])
def test_a_card_gets_no_number_that_no_card_has(api, body):
    from src.api.routes_catalog import CardFieldsChange

    with pytest.raises(ValueError):
        CardFieldsChange.model_validate(body)


def test_card_ids_and_page_sizes_are_real_numbers():
    from src.api.models import AppSettingsUpdate
    from src.api.routes_catalog import CardFieldsChange, CustomCardCreate

    for body in ({"id": 10**30, "name": "x", "type": "y"}, {"id": True, "name": "x", "type": "y"}):
        with pytest.raises(ValueError):
            CustomCardCreate.model_validate(body)
    for body in ({"deck_builder_page_size": True}, {"bulk_add_page_size": False}):
        with pytest.raises(ValueError):
            AppSettingsUpdate.model_validate(body)
    CardFieldsChange.model_validate({"atk": 5000, "def": -1, "expected": {"atk": 10**30}})  # a wrong one can be corrected


@pytest.mark.parametrize("card_id", [1099511627776.0, "1" + "0" * 30, " 2147483649 "])
def test_the_limit_of_a_card_id_holds_however_it_is_written(card_id):
    from src.api.routes_catalog import CustomCardCreate

    with pytest.raises(ValueError):
        CustomCardCreate.model_validate({"id": card_id, "name": "Too far", "type": "Spell Card"})


def test_an_assistant_does_not_empty_a_list_it_left_out_or_misspelled(app_env):
    api = app_env.api("write")
    made, typo, left, after, emptied, fresh = run(_calls(
        api,
        ("deck_create", {"name": "Dragons", "main": [1], "side": [2]}),
        ("deck_save", {"name": "Dragons", "main": [2], "sidee": [2]}),
        ("deck_save", {"name": "Dragons", "main": [2]}),
        ("deck_get", {"name": "Dragons"}),
        ("deck_save", {"name": "Dragons", "main": [2], "side": []}),  # extra holds nothing, so it may stay away
        ("deck_save", {"name": "Newer", "main": [1]}),
    ))
    assert "sidee" in _error(typo)
    assert "side" in _error(left)
    assert _data(after)["main"] == [1] and _data(after)["side"] == [2]
    assert _data(emptied)["deck"]["side"] == [] and _data(emptied)["deck"]["main"] == [2]
    assert _data(fresh)["deck"]["main"] == [1]


@pytest.mark.parametrize("name", ["shipping", "fees"])
def test_replacing_an_order_does_not_drop_an_amount_that_is_left_out(api, name):
    w = auth(api.keys["write"])
    body = {"seller": "x", "items": [], name: 1.5}
    made = api.client.post("/api/v1/purchases", json=body, headers=w).json()
    path = f"/api/v1/purchases/{made['id']}"
    r = api.client.put(path, json={"seller": "y", "items": []}, headers=w)
    assert r.status_code == 422 and name in r.text and "0" in r.text, r.text
    assert orders(api)[0][name] == 1.5
    assert api.client.put(path, json={"seller": "y", "items": [], name: 0}, headers=w).status_code == 200
    assert api.client.put(path, json={"seller": "z", "items": []}, headers=w).status_code == 200  # nothing there to lose


def test_replacing_an_order_does_not_drop_an_entered_total_that_is_left_out(api):
    w = auth(api.keys["write"])
    made = api.client.post("/api/v1/purchases", json={"seller": "x", "items": [], "total": 0}, headers=w).json()
    path = f"/api/v1/purchases/{made['id']}"
    r = api.client.put(path, json={"seller": "y", "items": []}, headers=w)
    assert r.status_code == 422 and "total" in r.text and "null" in r.text, r.text
    assert orders(api)[0]["total"] == 0
    assert api.client.put(path, json={"seller": "y", "items": [], "total": None}, headers=w).status_code == 200
    assert api.client.put(path, json={"seller": "z", "items": []}, headers=w).status_code == 200  # nothing there to lose
    priced = [{"card_id": 1, "set_code": "AAA-EN001", "unit_price": 2.0}]  # their sum is not a total that somebody entered
    assert api.client.put(path, json={"seller": "z", "items": priced}, headers=w).status_code == 200
    assert api.client.put(path, json={"seller": "w", "items": priced}, headers=w).status_code == 200


def test_a_body_of_bytes_is_refused_and_not_a_failure_of_the_server(api):
    r = api.client.post("/api/v1/imports", files={"file": ("a.pdf", b"%PDF-\x89\xff\xfe", "application/pdf")}, headers=auth(api.keys["write"]))
    assert r.status_code == 422, r.text
