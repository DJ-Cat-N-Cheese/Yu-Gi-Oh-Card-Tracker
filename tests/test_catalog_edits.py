"""Every change of the card database by hand can be taken back: completely, or not at all."""

import copy
import io
import json
import os
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from src.api import routes_catalog, routes_db
from src.api.auth import Principal, get_principal
from src.api.errors import ApiError, install_error_handlers
from src.services import app_data, card_pictures, catalog_edits, set_pictures
from src.services.catalog_edits import AlreadyUndone, EditRefused, NotNoted
from tests.test_catalog_auto import _restore_rows, env  # noqa: F401 (fixtures)
from tests.test_catalog_base import _base, _normal, _reloaded, _view, run


@pytest.fixture
def hand(env):  # noqa: F811
    service, edits = env.service, env.updates.edits

    def printing(card_id, code):
        return next(s["variant_id"] for s in _view(service)[card_id]["card_sets"] if s["set_code"] == code)

    async def imported():
        ok, _ = await service.import_from_yugipedia({"name": "New Oracle", "type": "Spell Card", "desc": "Text"},
                                                    [{"set_code": "ALP-EN099", "set_rarity": "Common", "set_name": "Alpha"}])
        assert ok

    changes = {
        "fields": lambda: service.update_card_fields(1, {"desc": "Mine", "atk": 5}),
        "own card": lambda: service.create_custom_card({"name": "Own Card", "type": "Trap Card"}),
        "import": imported,
        "delete card": lambda: service.delete_card(2),
        "add printing": lambda: service.add_card_variant(1, "Alpha", "ALP-EN050", "Common", image_id=1),
        "edit printing": lambda: service.update_card_variant(1, printing(1, "BET-001"), "BET-002", "Rare", 1),
        "delete printing": lambda: service.delete_card_variant(1, printing(1, "BET-001")),
        "delete the last printing": lambda: service.delete_card_variant(3, printing(3, "DEL-EN071")),
        "artwork": lambda: service.set_artwork(1, [printing(1, "BET-001"), printing(1, "ALP-EN001")], 77),
        "artwork as new": lambda: service.set_artwork(1, [printing(1, "BET-001"), printing(1, "ALP-EN001")], 77, True),
        "rename set": lambda: service.bulk_update_set_prefix("ALP", "ALX"),
        "rarity": lambda: service.bulk_add_rarity_to_set("ALP", "Common"),
        "delete set": lambda: service.bulk_delete_set("ALP"),
        "correct set": lambda: service.edit_set("ALP", "Alpha", {"name": "Alpha Strike"}),
    }
    def do(name):
        work = changes[name]()  # looks up printings, which needs a loop of its own
        return run(edits.change("en", name, lambda: work))[1]

    return SimpleNamespace(env=env, service=service, edits=edits, changes=changes, printing=printing, do=do)


NAMES = ["fields", "own card", "import", "delete card", "add printing", "edit printing", "delete printing", "delete the last printing",
         "artwork", "artwork as new", "rename set", "rarity", "delete set", "correct set"]


@pytest.mark.parametrize("name", NAMES)
def test_every_change_can_be_taken_back(hand, name):
    base, view, overlay = _base(hand.service), _view(hand.service), hand.service.overlay.language("en")
    edit = hand.do(name)
    assert _view(hand.service) != view
    assert run(hand.edits.undo(edit)) == {"id": edit, "summary": name}
    assert _view(hand.service) == view and _base(hand.service) == base
    assert _normal(_reloaded(hand.service)) == _normal(view)
    now = hand.service.overlay.language("en")
    assert (now.get("cards"), now.get("set_rules")) == (overlay.get("cards"), overlay.get("set_rules"))
    with pytest.raises(AlreadyUndone):
        run(hand.edits.undo(edit))


def test_who_asks_while_an_edit_is_saved_does_not_keep_the_cards_of_before(hand, monkeypatch):
    """The overlay is written before the cards in memory change, and the news of it make every page ask at once."""
    data, record = app_data.AppData(hand.service, SimpleNamespace(stamp=lambda: ())), hand.service._record_overlay
    archetypes = lambda catalog: json.loads(catalog.cards)["archetypes"]  # noqa: E731

    async def recorded(*args, **kwargs):
        await record(*args, **kwargs)
        assert "Mistaken" not in archetypes(await data.catalog())

    async def edit():
        await data.catalog()
        monkeypatch.setattr(hand.service, "_record_overlay", recorded)
        await hand.service.update_card_fields(1, {"archetype": "Mistaken"})
        return await data.catalog()

    assert "Mistaken" in archetypes(run(edit()))


@pytest.mark.parametrize("name", NAMES)
def test_on_top_of_earlier_changes_only_the_last_one_goes(hand, name):
    for earlier in ("rarity", "fields", "edit printing"):
        if earlier != name:
            hand.do(earlier)
    if name == "edit printing":
        hand.do("artwork")
    if name in ("delete printing", "artwork", "artwork as new"):  # its code was changed above
        hand.changes[name] = {"delete printing": lambda: hand.service.delete_card_variant(1, hand.printing(1, "BET-002")),
                              "artwork": lambda: hand.service.set_artwork(1, [hand.printing(1, "BET-002")], 77),
                              "artwork as new": lambda: hand.service.set_artwork(1, [hand.printing(1, "BET-002")], 77, True)}[name]
    view = _view(hand.service)
    edit = hand.do(name)
    run(hand.edits.undo(edit))
    assert _normal(_view(hand.service)) == _normal(view) == _normal(_reloaded(hand.service))


def test_a_card_that_was_changed_again_is_not_half_undone(hand):
    hand.changes["again"] = lambda: hand.service.update_card_fields(1, {"desc": "Again"})
    first, later = hand.do("fields"), hand.do("again")
    view = _view(hand.service)
    with pytest.raises(EditRefused, match="First Dragon was changed since"):
        run(hand.edits.undo(first))
    assert _view(hand.service) == view
    run(hand.edits.undo(later))
    run(hand.edits.undo(first))


def test_a_set_whose_cards_were_changed_since_keeps_its_name(hand):
    renamed = hand.do("rename set")
    hand.changes["later"] = lambda: hand.service.update_card_variant(2, hand.printing(2, "ALX-EN005"), "ALX-EN006", "Rare", 2)
    later = hand.do("later")
    with pytest.raises(EditRefused, match="Second Mage"):
        run(hand.edits.undo(renamed))
    hand.changes["other set"] = lambda: hand.service.bulk_delete_set("BET")
    other = hand.do("other set")
    run(hand.edits.undo(later))
    run(hand.edits.undo(renamed))  # another set that was changed since does not matter
    run(hand.edits.undo(other))


def test_a_printing_that_a_collection_has_stays(hand):
    edit = hand.do("add printing")
    hand.env.owned.printings.ids.add(hand.printing(1, "ALP-EN050"))
    with pytest.raises(EditRefused, match="a collection has copies"):
        run(hand.edits.undo(edit))


def test_a_printing_stays_although_the_collection_has_another_id_for_it(hand):
    from src.core.models import CollectionCard, CollectionEntry, CollectionVariant

    edit = hand.do("add printing")
    added = next(s for s in _view(hand.service)[1]["card_sets"] if s["set_code"] == "ALP-EN050")
    for code, rarity, stays in (("ALP-EN051", added["set_rarity"], False), ("ALP-EN050", "Another Rare", False),
                                ("alp-en050", added["set_rarity"].upper(), True)):
        hand.env.owned.printings.names.clear()
        hand.env.owned.printings.add(CollectionCard(card_id=1, name="First Dragon", variants=[
            CollectionVariant(variant_id="made-by-the-page", set_code=code, rarity=rarity, entries=[CollectionEntry(quantity=1)])]))
        assert hand.env.owned.printings.has(1, added) == stays and not hand.env.owned.printings.has(2, added)
    with pytest.raises(EditRefused, match="a collection has copies"):
        run(hand.edits.undo(edit))


@pytest.mark.parametrize("variant_id, image, stays", [
    ("old", None, False), ("old", 1, False),  # the printing that was there before, by its id
    ("made-by-the-page", None, False), ("made-by-the-page", 1, False),  # and by its artwork, the first one of the card
    ("new", 77, True), ("made-by-the-page", 77, True),
])
def test_a_new_artwork_goes_unless_a_collection_has_it(hand, variant_id, image, stays):
    from src.core.models import CollectionCard, CollectionEntry, CollectionVariant

    old = next(s for s in _view(hand.service)[1]["card_sets"] if s["set_code"] == "BET-001")
    before = _view(hand.service)
    edit = hand.do("artwork as new")
    new = next(s for s in _view(hand.service)[1]["card_sets"] if s["set_code"] == "BET-001" and s["card_image_id"] == 77)
    assert (new["set_rarity"], old["variant_id"]) == (old["set_rarity"], hand.printing(1, "BET-001"))
    hand.env.owned.printings.add(CollectionCard(card_id=1, name="First Dragon", variants=[CollectionVariant(
        variant_id={"old": old["variant_id"], "new": new["variant_id"]}.get(variant_id, variant_id), set_code="BET-001", rarity=old["set_rarity"],
        image_id=image, entries=[CollectionEntry(quantity=1)])]))
    if stays:
        with pytest.raises(EditRefused, match="a collection has copies"):
            run(hand.edits.undo(edit))
    else:
        run(hand.edits.undo(edit))
        assert _view(hand.service) == before


def test_nothing_changed_is_nothing_to_undo(hand):
    assert run(hand.edits.change("en", "same", lambda: hand.service.update_card_fields(1, {"name": "First Dragon"})))[1] is None


@pytest.mark.parametrize("step", ["_reload_view", "_mark"])
def test_an_undo_that_was_interrupted_can_be_repeated(hand, monkeypatch, step):
    view, edit = _view(hand.service), hand.do("rename set")

    def stop(*_):
        raise KeyboardInterrupt

    with monkeypatch.context() as broken:
        broken.setattr(hand.service if step == "_reload_view" else hand.edits, step, stop)
        with pytest.raises(KeyboardInterrupt):
            run(hand.edits.undo(edit))
    run(hand.edits.undo(edit))
    assert _reloaded(hand.service) == view


@pytest.mark.parametrize("name", NAMES)
def test_a_change_whose_way_back_cannot_be_written_down_is_not_made(hand, monkeypatch, name):
    def full(*_, **__):
        raise OSError(28, "No space left on device")

    base, view, overlay = _base(hand.service), _view(hand.service), hand.service.overlay.language("en")
    monkeypatch.setattr(catalog_edits, "write_json", full)
    with pytest.raises(NotNoted, match="Nothing was changed"):
        hand.do(name)
    assert _view(hand.service) == view and _base(hand.service) == base
    assert _normal(_reloaded(hand.service)) == _normal(view)
    now = hand.service.overlay.language("en")
    assert (now.get("cards"), now.get("set_rules")) == (overlay.get("cards"), overlay.get("set_rules"))


def test_a_change_of_a_set_needs_the_file_that_keeps_it_for_good(hand, monkeypatch):
    real = catalog_edits.write_json

    def full(path, *args, **kwargs):
        if path == hand.edits.sets_path:
            raise OSError(28, "No space left on device")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(catalog_edits, "write_json", full)
    assert hand.do("fields")  # this one does not need it
    view = _view(hand.service)
    with pytest.raises(NotNoted):
        hand.do("rename set")
    assert _view(hand.service) == view and run(hand.edits.own("en"))["sets"] == []


def test_artwork_that_would_make_two_equal_printings_is_named(hand):
    run(hand.service.add_card_variant(1, "Beta", "BET-001", "Ultra Rare", image_id=77))
    done = run(hand.service.set_artwork(1, [hand.printing(1, "BET-001"), hand.printing(1, "ALP-EN001")], 77))
    assert done["changed"] == 1 and [s.set_code for s in done["skipped"]] == ["BET-001"]


def test_the_own_changes_are_listed(hand):
    for name in ("fields", "add printing", "own card", "delete card", "rename set"):
        hand.do(name)
    own = run(hand.edits.own("en"))
    lines = {line["name"]: line for line in own["cards"]}
    assert (lines["First Dragon"]["fields"], lines["First Dragon"]["added"]) == (["atk", "desc"], 1)
    assert lines["Own Card"]["is_own"] and lines["Second Mage"]["deleted"] and own["sets"][0]["renamed_to"] == "ALX"


def test_a_change_of_a_set_is_taken_back_from_the_list_of_own_changes(api, hand):
    before = _normal(_view(hand.service))
    listed = lambda: _ok(api.get("/api/v1/db/edits"))["sets"]  # noqa: E731
    back = lambda line: api.post(f"/api/v1/db/edits/{line['undo_id']}/undo")  # noqa: E731
    hand.do("rename set")
    _ok(api.patch("/api/v1/db/sets/ALX", json={"set_name": "Alpha", "name": "Alpha Strike"}))
    _ok(api.delete("/api/v1/db/sets/BET"))
    renamed, corrected, deleted = listed()
    assert back(renamed).json()["detail"] == "Alpha Strike was changed since; undo that first"
    _ok(back(corrected))  # the delete of another set came later and does not matter
    renamed, deleted = listed()
    _ok(back(renamed))
    (deleted,) = listed()
    _ok(back(deleted))
    assert listed() == [] and _normal(_view(hand.service)) == before


def test_the_edits_file_stays_small(hand, monkeypatch):
    monkeypatch.setattr(catalog_edits, "KEEP", 2)
    first = hand.do("fields")
    hand.do("add printing"), hand.do("rarity")
    with pytest.raises(LookupError):
        run(hand.edits.undo(first))


# --------------------------------------------------------------------------- over the API


@pytest.fixture
def api(hand, monkeypatch):
    app = FastAPI()
    for module in (routes_catalog, routes_db):
        monkeypatch.setattr(module, "ygo_service", hand.service)
        app.include_router(module.router)
    monkeypatch.setattr(routes_db.updates, "catalog_updates", hand.env.updates)
    app.dependency_overrides[get_principal] = lambda: Principal(kind="session", name="tester", scope="admin")
    return TestClient(app)


def _ok(answer):
    assert answer.status_code < 300, answer.text
    return answer.json()


def test_every_route_that_changes_something_says_how_to_undo_it(api, hand):
    view, vid = _view(hand.service), hand.printing(1, "BET-001")
    card = "/api/v1/db/cards/1"
    calls = [
        ("POST", "/api/v1/db/cards", {"name": "Own", "type": "Spell Card"}), ("PATCH", card, {"atk": 1}), ("DELETE", card, None),
        ("POST", f"{card}/variants", {"set_code": "ALP-EN009", "set_rarity": "Common"}),
        ("PATCH", f"{card}/variants/{vid}", {"set_rarity": "Common"}), ("DELETE", f"{card}/variants/{vid}", None),
        ("POST", f"{card}/artwork", {"variant_ids": [vid], "image_id": 77}),
        ("POST", "/api/v1/db/sets/ALP/rename", {"new_prefix": "NEW"}), ("POST", "/api/v1/db/sets/ALP/rarities", {"rarity": "Common"}),
        ("DELETE", "/api/v1/db/sets/ALP", None), ("PATCH", "/api/v1/db/sets/ALP", {"set_name": "Alpha", "name": "Alpha Strike"}),
    ]
    for method, path, body in calls:
        undo_id = _ok(api.request(method, path, json=body))["undo_id"]
        assert _view(hand.service) != view, path
        _ok(api.post(f"/api/v1/db/edits/{undo_id}/undo"))
        assert _normal(_view(hand.service)) == _normal(view), path
    again = api.post(f"/api/v1/db/edits/{undo_id}/undo")
    assert again.status_code == 409 and api.post("/api/v1/db/edits/ce-0/undo").status_code == 404
    with_code = pytest.raises(ApiError, run, routes_catalog.undo_edit(undo_id)).value
    assert with_code.code == "already_undone"


def test_the_form_of_a_card_knows_what_was_changed(api, hand):
    vid = hand.printing(1, "BET-001")
    _ok(api.patch("/api/v1/db/cards/1", json={"desc": "Mine"}))
    _ok(api.delete(f"/api/v1/db/cards/1/variants/{vid}"))
    entry = _ok(api.get("/api/v1/db/cards/1/entry"))
    assert entry["fields"] == ["desc"] and entry["removed"] == [{"variant_id": vid, "set_code": "BET-001", "set_rarity": "Ultra Rare"}]
    hand.env.owned.printings.ids.add(hand.printing(1, "ALP-EN001"))
    assert _ok(api.get("/api/v1/db/cards/1/entry"))["in_collections"] == [hand.printing(1, "ALP-EN001")]
    _ok(api.delete("/api/v1/db/cards/2"))
    assert _ok(api.get("/api/v1/db/cards/2/entry"))["card"] is None  # deleted by hand, but not unknown
    assert api.get("/api/v1/db/cards/99/entry").status_code == 404
    assert [line["card_id"] for line in _ok(api.get("/api/v1/db/edits"))["cards"]] == [1, 2]


def test_removing_the_own_changes_of_a_card_can_be_undone_too(api, hand):
    _ok(api.patch("/api/v1/db/cards/1", json={"desc": "Mine"}))
    undo_id = _ok(api.delete("/api/v1/db/cards/1/edits"))["undo_id"]
    assert _view(hand.service)[1]["desc"] == "Original text."
    _ok(api.post(f"/api/v1/db/edits/{undo_id}/undo"))
    assert _view(hand.service)[1]["desc"] == "Mine"


def test_a_card_comes_by_link_with_the_chosen_printings(api, hand, monkeypatch):
    page = {"name": "First Dragon", "type": "Normal Monster", "desc": "Text", "atk": 1, "def": 2, "image_url": None, "image_url_small": None,
            "sets": [{"set_code": code, "set_name": "Alpha", "set_rarity": "Ultra Rare"} for code in ("ALP-EN001", "ALP-EN101", "ALP-EN102")]}

    async def details(url):
        return copy.deepcopy(page) if url.endswith("First_Dragon") else {"name": "Main Page", "type": "Normal Monster", "desc": "", "sets": []}

    monkeypatch.setattr(routes_db.yugipedia_service, "get_card_details", details)
    url, view = "https://yugipedia.com/wiki/First_Dragon", _view(hand.service)
    preview = _ok(api.post("/api/v1/db/import/card/preview", json={"url": url}))
    assert preview["card_id"] == 1 and [s["is_known"] for s in preview["printings"]] == [True, False, False]
    chosen = {"url": url, "printings": [{"set_code": "ALP-EN101", "set_rarity": "Ultra Rare"}]}
    undo_id = _ok(api.post("/api/v1/db/import/card", json=chosen))["undo_id"]
    codes = {s["set_code"] for s in _view(hand.service)[1]["card_sets"]}
    assert "ALP-EN101" in codes and "ALP-EN102" not in codes
    _ok(api.post(f"/api/v1/db/edits/{undo_id}/undo"))
    assert _normal(_view(hand.service)) == _normal(view)
    page["sets"].pop(1)
    assert api.post("/api/v1/db/import/card", json=chosen).status_code == 409
    for path in ("", "/preview"):  # any other page would become a "Normal Monster" without text
        assert api.post(f"/api/v1/db/import/card{path}", json={"url": "https://yugipedia.com/wiki/Main_Page"}).status_code == 400
    assert _normal(_view(hand.service)) == _normal(view)


def _names(service, code):
    return {s["set_name"] for card in _view(service).values() for s in card["card_sets"] if s["set_code"].startswith(f"{code}-")}


def test_name_day_and_picture_of_one_set_are_corrected_and_stay_after_an_update(api, hand, monkeypatch, tmp_path):
    service, listed = hand.service, [{"set_name": "Alpha", "set_code": "ALP", "tcg_date": "2002-03-08", "num_of_cards": 3},
                                     {"set_name": "Alpha Anniversary", "set_code": "ALP", "tcg_date": "2023-07-13", "num_of_cards": 1}]
    monkeypatch.setattr(set_pictures.image_manager, "sets_dir", str(tmp_path / "sets"))
    run(service.store_set_list(listed))
    hand.do("add printing")  # its set name stands in the own change
    shown = lambda: {s["name"]: s for s in json.loads(run(app_data.AppData(service, SimpleNamespace(stamp=lambda: ())).catalog()).printings)["sets"] if s["code"] == "ALP"}  # noqa: E731
    assert shown()["Alpha"]["released"] == "2002-03-08"
    path = "/api/v1/db/sets/ALP"
    first = _ok(api.patch(path, json={"set_name": "Alpha", "name": " Alpha  Strike ", "date": "2002-03-09"}))["undo_id"]
    assert service.source_set_names() == {("ALP", "alpha strike"): "Alpha"} and shown()["Alpha Strike"]["source_name"] == "Alpha"
    assert _names(service, "ALP") == {"Alpha Strike"} and shown()["Alpha Strike"]["released"] == "2002-03-09"
    picture = io.BytesIO()
    Image.new("RGB", (300, 400), "teal").save(picture, "PNG")
    second = _ok(api.post(f"{path}/picture", data={"set_name": "Alpha Strike"}, files={"file": ("a.png", picture.getvalue(), "image/png")}))["undo_id"]
    name = shown()["Alpha Strike"]["picture"]
    assert os.path.isfile(set_pictures.own_path(name))
    run(service.store_set_list(listed))  # the next update still calls it "Alpha"
    assert _normal(_reloaded(service)) == _normal(_view(service)) and shown()["Alpha Strike"]["picture"] == name
    entries = {s["name"]: s for s in run(service.get_all_sets_info()) if s["code"] == "ALP"}
    assert entries["Alpha Strike"]["date"] == "2002-03-09" and entries["Alpha Anniversary"]["date"] == "2023-07-13"
    assert [(s["name"], s["corrected"]) for s in _ok(api.get("/api/v1/db/edits"))["sets"]] == [
        ("Alpha", {"name": "Alpha Strike", "date": "2002-03-09", "picture": None}), ("Alpha Strike", {"name": None, "date": None, "picture": name})]
    _ok(api.post(f"/api/v1/db/edits/{second}/undo")), _ok(api.post(f"/api/v1/db/edits/{first}/undo"))
    assert _names(service, "ALP") == {"Alpha"} and shown()["Alpha"] == {**shown()["Alpha"], "released": "2002-03-08", "picture": None}


def _only_listed(service, name):
    """The list of sets has nothing but this one."""
    run(service.store_set_list([{"set_name": name, "set_code": "ALP", "tcg_date": "2002-03-08", "num_of_cards": 3}]))
    service._set_registry = {sid: {**entry, "names": []} for sid, entry in service._set_registry.items() if entry["name"] == name}
    service._refresh_set_views()


def test_a_correction_never_goes_to_another_set_with_the_code(api, hand):
    service, path = hand.service, "/api/v1/db/sets/ALP"
    entries = lambda: [(s["name"], s["date"]) for s in run(service.get_all_sets_info()) if s["code"] == "ALP"]  # noqa: E731
    _only_listed(service, "Alpha")
    first = run(service.load_card_database("en"))[0]
    _ok(api.post(f"/api/v1/db/cards/{first.id}/variants", json={"set_code": "ALP-SE009", "set_rarity": "Common", "set_name": "Alpha: Special Edition"}))
    assert api.patch(path, json={"set_name": "Alpha: Special Edition", "date": "2023-07-13"}).status_code == 409
    _ok(api.patch(path, json={"set_name": "Alpha: Special Edition", "name": "Party"}))
    assert entries() == [("Alpha", "2002-03-08")] and "Party" in _names(service, "ALP")


def test_one_set_that_the_list_calls_something_else_is_still_found(api, hand):
    service = hand.service
    _only_listed(service, "The Alpha")
    _ok(api.patch("/api/v1/db/sets/ALP", json={"set_name": "Alpha", "date": "2002-03-09"}))
    assert [(s["name"], s["date"]) for s in run(service.get_all_sets_info()) if s["code"] == "ALP"] == [("Alpha", "2002-03-09")]


def test_a_correction_of_a_set_that_cannot_be_is_refused(api, hand):
    view, path = _view(hand.service), "/api/v1/db/sets/ALP"
    assert api.patch(path, json={"set_name": "Nobody", "name": "x"}).status_code == 404
    assert api.patch(path, json={"set_name": "Alpha", "name": " "}).status_code == 422
    assert api.patch(path, json={"set_name": "Alpha"}).status_code == 400
    assert api.post(f"{path}/picture", data={"set_name": "Alpha"}, files={"file": ("a.png", b"text", "image/png")}).status_code in (400, 415, 422)
    assert _view(hand.service) == view


def test_a_set_comes_by_link(api, hand, monkeypatch):
    async def details(_):
        return {"name": "Alpha", "code": "ALP", "date": None, "image_url": None,
                "cards": [{"name": "First Dragon", "set_code": "ALP-EN001", "set_rarity": "Ultra Rare"},
                          {"name": "Second Mage", "set_code": "ALP-EN060", "set_rarity": "Common"}]}

    monkeypatch.setattr(routes_db.yugipedia_service, "get_set_details", details)
    body, view = {"url": "https://yugipedia.com/wiki/Alpha"}, _view(hand.service)
    assert [c["is_known"] for c in _ok(api.post("/api/v1/db/import/set/preview", json=body))["cards"]] == [True, False]
    undo_id = _ok(api.post("/api/v1/db/import/set", json=body))["undo_id"]
    assert "ALP-EN060" in {s["set_code"] for s in _view(hand.service)[2]["card_sets"]}
    _ok(api.post(f"/api/v1/db/edits/{undo_id}/undo"))
    assert _normal(_view(hand.service)) == _normal(view)


@pytest.mark.parametrize("day, released", [("2099-01-01", "announced"), ("2002-03-08", "yes"), (None, "unknown")])
def test_a_set_that_is_not_released_is_added_with_a_warning(api, hand, monkeypatch, day, released):
    async def details(_):
        return {"name": "Alpha", "code": "ALP", "date": day, "image_url": None,
                "cards": [{"name": "Second Mage", "set_code": "ALP-EN060", "set_rarity": "Common"}]}

    monkeypatch.setattr(routes_db.yugipedia_service, "get_set_details", details)
    body = {"url": "https://yugipedia.com/wiki/Alpha"}
    assert _ok(api.post("/api/v1/db/import/set/preview", json=body))["released"] == released
    warnings = _ok(api.post("/api/v1/db/import/set", json=body))["warnings"]
    assert [day in warning for warning in warnings] == ([True] if released == "announced" else [])
    assert "ALP-EN060" in {s["set_code"] for s in _view(hand.service)[2]["card_sets"]}


def test_a_new_picture_is_kept_and_then_given_to_a_printing(api, hand, tmp_path, monkeypatch):
    monkeypatch.setattr(card_pictures.image_manager, "images_dir", str(tmp_path / "pictures"))
    (tmp_path / "pictures").mkdir()
    data = io.BytesIO()
    Image.new("RGB", (400, 580), "red").save(data, "PNG")
    view = _view(hand.service)
    image_id = _ok(api.post("/api/v1/db/cards/1/pictures", files={"file": ("a.png", data.getvalue(), "image/png")}))["image_id"]
    assert len(list((tmp_path / "pictures").iterdir())) == 2 and _view(hand.service) == view
    large = io.BytesIO()
    Image.new("RGB", (900, 1300), "blue").save(large, "PNG")
    both = _ok(api.post("/api/v1/db/cards/1/pictures", files={"file": ("a.png", data.getvalue(), "image/png"), "large_file": ("b.png", large.getvalue(), "image/png")}))
    colours = {name: Image.open(tmp_path / "pictures" / name).convert("RGB").getpixel((5, 5)) for name in (f"{both['image_id']}.jpg", f"{both['image_id']}_high.jpg")}
    assert [max("rgb", key=lambda c, value=value: value["rgb".index(c)]) for value in colours.values()] == ["r", "b"]
    _ok(api.patch(f"/api/v1/db/cards/1/variants/{hand.printing(1, 'BET-001')}", json={"image_id": image_id}))
    assert image_id in {s.get("card_image_id") for s in _view(hand.service)[1]["card_sets"]}
    assert api.post("/api/v1/db/cards/1/pictures", files={"file": ("a.png", b"no picture", "image/png")}).status_code == 422
    assert api.post("/api/v1/db/cards/99/pictures", files={"file": ("a.png", data.getvalue(), "image/png")}).status_code == 404


@pytest.mark.parametrize("name", ["fields", "add", "edit", "delete", "artwork", "artwork as new", "rename set", "rarity", "delete set", "delete card"])
@pytest.mark.parametrize("in_base", [False, True])
def test_changes_of_a_card_made_by_hand_can_be_taken_back(hand, name, in_base):
    service = hand.service
    own = run(service.create_custom_card({"name": "Own Card", "type": "Trap Card"})).id
    for code in ("OWN-EN001", "OWN-EN002"):
        run(service.add_card_variant(own, "Own Set", code, "Common"))
    assert own not in {c["id"] for c in _base(service)}
    if in_base:  # as older versions left it
        service._save_db_file([*_base(service), _view(service)[own]], "en")
        _reloaded(service)
    ids = [s["variant_id"] for s in _view(service)[own]["card_sets"]]
    hand.changes.update({
        "fields": lambda: service.update_card_fields(own, {"desc": "Mine"}),
        "add": lambda: service.add_card_variant(own, "Own Set", "OWN-EN003", "Common"),
        "edit": lambda: service.update_card_variant(own, ids[0], "OWN-EN009", "Rare", None),
        "delete": lambda: service.delete_card_variant(own, ids[0]),
        "artwork": lambda: service.set_artwork(own, ids, 77),
        "artwork as new": lambda: service.set_artwork(own, ids, 77, True),
        "rename set": lambda: service.bulk_update_set_prefix("OWN", "NEW"),
        "rarity": lambda: service.bulk_add_rarity_to_set("OWN", "Rare"),
        "delete set": lambda: service.bulk_delete_set("OWN"),
        "delete card": lambda: service.delete_card(own),
    })
    view = _view(service)
    edit = hand.do(name)
    assert _view(service) != view
    run(hand.edits.undo(edit))
    assert _normal(_view(service)) == _normal(view) == _normal(_reloaded(service))


def test_a_card_is_corrected_only_while_it_is_as_it_was_seen(api, hand):
    install_error_handlers(api.app)
    card = "/api/v1/db/cards/1"
    seen = {"desc": _view(hand.service)[1]["desc"]}
    _ok(api.patch(card, json={"desc": "Other device.", "expected": {"desc": seen["desc"]}}))
    before = _view(hand.service)
    late = api.patch(card, json={"desc": "Mine.", "archetype": "Mine", "expected": {"desc": seen["desc"], "archetype": ""}})
    assert late.status_code == 409 and late.json()["code"] == "revision_changed"
    assert late.json()["current"] == {"desc": "Other device.", "archetype": None}
    assert _view(hand.service) == before
    assert _ok(api.patch(card, json={"archetype": "Mine", "expected": {"archetype": None}}))["desc"] == "Other device."
    assert _ok(api.patch(card, json={"desc": "As before."}))["desc"] == "As before."  # without it, as before


def _everything(service):
    from src.services import ygo_api

    with open(ygo_api.SETS_FILE, encoding="utf-8") as sets:
        return _view(service), service.overlay.language("en"), sets.read()


@pytest.mark.parametrize("old, new, name", [("ALP", "BET", "Beta"), ("ALP", "bet", "Beta"), ("BET", "ALP", "Alpha")])
def test_a_set_cannot_take_the_code_of_another_set(api, hand, old, new, name):
    install_error_handlers(api.app)
    run(hand.service.fetch_all_sets())
    before = _everything(hand.service)
    answer = api.post(f"/api/v1/db/sets/{old}/rename", json={"new_prefix": new})
    assert answer.status_code == 409, answer.text
    assert (answer.json()["detail"], answer.json()["code"], answer.json()["field"]) == (f"{new.upper()} is the code of {name}", "code_taken", "new_prefix")
    assert _everything(hand.service) == before


def test_a_new_set_cannot_take_the_code_of_another_set(api, hand):
    install_error_handlers(api.app)
    run(hand.service.fetch_all_sets())
    before = _everything(hand.service)
    path, printing = "/api/v1/db/cards/1/variants", {"set_code": "BET-009", "set_rarity": "Common"}
    answer = api.post(path, json={**printing, "set_name": "Brand New"})
    assert (answer.status_code, answer.json()["detail"], answer.json()["field"]) == (409, "BET is the code of Beta", "set_code")
    assert _everything(hand.service) == before
    _ok(api.post(path, json={**printing, "set_name": "beta"}))
    # Alpha and its anniversary edition share a code at the source.
    _ok(api.post(path, json={"set_code": "ALP-EN009", "set_rarity": "Common", "set_name": "Alpha (Anniversary Edition)"}))
    _ok(api.post(path, json={"set_code": "NEW-EN009", "set_rarity": "Common", "set_name": "Brand New"}))


@pytest.mark.parametrize("code", ["a b/c", "ALP-EN0 01", "ALP\U0001F600-EN001", "A" * 21, "ALP--001", "-EN001"])
def test_a_set_code_that_is_no_code_is_refused(api, hand, code):
    first = run(hand.service.load_card_database("en"))[0]
    path = f"/api/v1/db/cards/{first.id}/variants"
    answer = api.post(path, json={"set_code": code, "set_rarity": "Common"})
    assert answer.status_code == 422 and "letters, digits" in answer.text
    assert api.patch(f"{path}/{first.card_sets[0].variant_id}", json={"set_code": code}).status_code == 422
    assert api.post("/api/v1/db/sets/ALP/rename", json={"new_prefix": code}).status_code == 422


@pytest.mark.parametrize("code", ["LOB-EN001", "MF03-EN0??", "DL17-002", "STP7-ENS02"])
def test_the_codes_of_real_sets_pass(code):
    assert routes_catalog.VariantCreate(set_code=code, set_rarity="Common").set_code == code


def test_a_removal_that_has_ended_leaves_no_line_under_changed(api, hand):
    first = run(hand.service.load_card_database("en"))[0]
    from src.services import catalog_overlay

    overlay = hand.service.overlay
    with overlay.lock():
        doc = overlay.load()
        section = doc["languages"].setdefault("en", catalog_overlay.empty_language())
        catalog_overlay.record_variant_delete(section, first.id, first.card_sets[0])
        section["cards"][str(first.id)]["variants"][first.card_sets[0].variant_id]["until"] = "2000-01-01"
        overlay.save(doc)
    assert _ok(api.get("/api/v1/db/edits"))["cards"] == []
