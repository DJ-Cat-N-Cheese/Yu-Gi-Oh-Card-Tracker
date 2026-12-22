"""Pictures of cards over the API: exact printings only, own scans, new artworks."""

import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api import common, routes, routes_pictures
from src.api.auth import Principal, get_principal
from src.core.models import ApiCardImage, ApiCardSet
from src.services import card_pictures, image_sync
from src.api.errors import install_error_handlers
from src.services.image_manager import image_manager
from tests.api_coverage_helpers import env, history, make_card  # noqa: F401
from tests.test_card_scans import FILE, entry, match, old, picture, start, store  # noqa: F401

PRINTING = {"set_code": "LOB-001", "rarity": "Ultra Rare", "language": "EN", "first_edition": False, "image_id": 1}
API = "/api/v1"


@pytest.fixture
def client(env):  # noqa: F811
    app = FastAPI()
    install_error_handlers(app)
    app.include_router(routes.router)
    app.dependency_overrides[get_principal] = lambda: Principal(kind="user", name="admin", scope="admin")
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def pictures(tmp_path, monkeypatch):
    """A picture folder and an index with what each file is."""
    folder = tmp_path / "images"
    folder.mkdir()
    monkeypatch.setattr(image_manager, "images_dir", str(folder))
    monkeypatch.setattr(image_sync, "INDEX_FILE", str(tmp_path / "image_sources.json"))

    def write(files):
        for name in files:
            (folder / name).write_bytes(picture())
        (tmp_path / "image_sources.json").write_text(json.dumps({"images": {
            name: {"source": "yugipedia", "url": f"https://ms.yugipedia.com/a/b/{file}",
                   "page": f"https://yugipedia.com/wiki/File:{file}", "sha256": "x"} for name, file in files.items()}}))
    return SimpleNamespace(folder=folder, write=write)


def use_cards(monkeypatch, *cards):
    async def load(language="en"):
        return list(cards)
    monkeypatch.setattr(common.ygo_service, "load_card_database", load)


def card_with(*printings):
    card = make_card(1, "Blue-Eyes White Dragon", alt_image=1001)
    card.card_images += [ApiCardImage(id=n, image_url="", image_url_small="") for n in (1002, 1003)]
    card.card_sets = [ApiCardSet(set_name="S", set_code=code, set_rarity=rarity, card_image_id=image, variant_id=f"v{n}")
                      for n, (code, rarity, image) in enumerate(printings)]
    return card


# --------------------------------------------------------------------------- pictures of the catalog


@pytest.mark.parametrize("name, shown", [
    ("BlueEyes-LOB-EN-UR-1E.png", ("LOB-EN001", True)),
    ("BlueEyes-LOB-EN-UR-UE.png", ("LOB-EN001", False)),
    ("BlueEyes-LOB-DE-UR-1E.png", ("LOB-DE001", True)),   # another language of the same line: its own printing
    ("BlueEyes-LOB-EN-UR-1E-OP.png", None), ("BlueEyes-LOB-EN-UR-OP.png", None), ("BlueEyes-LOB-EN-UR-1E-DT.png", None),
    ("BlueEyes-LOB-EN-ScR-1E.png", None),                  # another rarity
    ("BlueEyes-SDK-EN-UR-1E.png", None),                   # another set
    ("BlueEyes-LOB-EN-UR-LE.png", None),                   # says limited, the code does not
    ("BlueEyes.png", None),
])
def test_a_real_picture_belongs_to_exactly_one_printing(client, pictures, monkeypatch, name, shown):  # noqa: F811
    use_cards(monkeypatch, card_with(("LOB-EN001", "Ultra Rare", 1001), ("SDK-EN001", "Rare", None)))
    pictures.write({"1001_high.jpg": name, "1001.jpg": name})
    real = client.get(f"{API}/card-pictures").json()["real"]
    assert [(one["set_code"], one["first_edition"]) for one in real] == ([shown] if shown else [])
    if shown:
        assert real[0]["card_id"] == 1 and real[0]["picture_id"] == 1001 and real[0]["rarity"] == "Ultra Rare"


def test_a_photo_is_named_with_its_printing(client, pictures, monkeypatch):  # noqa: F811
    """`web/src/data/query/pictures.test.ts` builds on this form."""
    pictures.write({"1001.jpg": "BlueEyes-LOB-EN-UR-1E.png", "1002.jpg": "BlueEyes-SDK-EN-UR-1E.png", "1003.jpg": "BlueEyes.png"})
    use_cards(monkeypatch, card_with(("LOB-EN001", "Ultra Rare", 1001), ("LOB-EN001", "Ultra Rare", 1002), ("LOB-EN001", "Ultra Rare", 1)))
    body = client.get(f"{API}/card-pictures/1").json()
    shows = {"set_code": "LOB-EN001", "rarity": "Ultra Rare", "language": "EN", "first_edition": True, "image_id": 1001}
    assert {one["picture_id"]: (one["photo"], one["shows"]) for one in body["catalog"]} == {
        1: (False, None), 1001: (True, shows), 1002: (True, None), 1003: (False, None)}
    assert body["real"] == [{"card_id": 1, "picture_id": 1001, **shows}]
    assert client.get(f"{API}/card-pictures").json()["photos"] == [1001, 1002]


def test_a_card_whose_main_picture_is_a_photo_names_a_neutral_one(client, pictures, monkeypatch):  # noqa: F811
    """G1-R2-06: a tile of another printing shows that one instead of the photo."""
    card = card_with(("LOB-EN001", "Ultra Rare", 1))
    main = card.get_best_image_id()
    use_cards(monkeypatch, card)
    neutral = lambda: client.get(f"{API}/card-pictures").json()["neutral"]  # noqa: E731
    pictures.write({"1002.jpg": "BlueEyes-SDK-EN-UR-1E.png"})
    assert neutral() == []  # the main picture is neutral itself
    pictures.write({f"{main}.jpg": "BlueEyes-LOB-EN-UR-1E.png", "1001.jpg": "BlueEyes-SDK-EN-UR-1E.png"})
    assert neutral() == [{"card_id": 1, "picture_id": 1002}]
    pictures.write({f"{one}.jpg": "BlueEyes-LOB-EN-UR-1E.png" for one in (main, 1001, 1002, 1003)})
    assert neutral() == []  # there is nothing else


def test_a_real_picture_whose_file_is_gone_is_not_offered(client, pictures, monkeypatch):  # noqa: F811
    use_cards(monkeypatch, card_with(("LOB-EN001", "Ultra Rare", 1001)))
    pictures.write({"1001.jpg": "BlueEyes-LOB-EN-UR-1E.png"})
    (pictures.folder / "1001.jpg").unlink()
    assert client.get(f"{API}/card-pictures").json()["real"] == []


def test_the_main_picture_comes_first_and_an_own_scan_is_never_among_them(client, pictures, store, start):  # noqa: F811
    [key] = start(entry())
    store.add(picture(), 1, link={"file": FILE, "key": key})
    body = client.get(f"{API}/card-pictures/1").json()
    assert [one["picture_id"] for one in body["catalog"]] == [1, 1001]
    assert len(body["scans"]) == 1 and "trail" not in body["scans"][0]
    assert client.get(f"{API}/card-pictures/99").status_code == 404


# --------------------------------------------------------------------------- own scans


def add(client, data=None, content=None, **fields):  # noqa: F811
    fields = {"card_id": "1", **{name: value if isinstance(value, str) else json.dumps(value)
                                 for name, value in fields.items()}}
    return client.post(f"{API}/card-scans", data=fields, files={"picture": ("a.jpg", content or picture(), "image/jpeg")})


def test_scans_are_counted_per_exact_printing_and_open_ones_stay_out(client, store, start, old):  # noqa: F811
    [key] = start(entry())
    assert add(client, link={"file": FILE, "key": key}, quality="poor", quality_reason="blurry").status_code == 201
    assert add(client, printing=PRINTING).status_code == 201
    assert add(client, printing={**PRINTING, "first_edition": True}).status_code == 201
    store.save(old(), match("open"), 1)
    body = client.get(f"{API}/card-pictures").json()
    assert body["open_scans"] == 1
    assert sorted((one["first_edition"], one["scans"], one["poor"]) for one in body["scans"]) == [
        (False, 2, 1), (True, 1, 0)]
    card = client.get(f"{API}/card-pictures/1").json()
    assert len(card["scans"]) == 3 and card["open_scans"] == 1


def test_scans_of_sold_copies_are_not_counted_in_lists(client, store, start, env):  # noqa: F811
    [key] = start(entry())
    add(client, link={"file": FILE, "key": key})
    env.pm.delete_collection(FILE)
    assert client.get(f"{API}/card-pictures").json()["scans"] == []
    assert client.get(f"{API}/card-pictures/1").json()["scans"][0]["link"]["gone_at"]


def test_the_list_filters_by_printing_and_copy(client, store, start):  # noqa: F811
    [key] = start(entry())
    linked = add(client, link={"file": FILE, "key": key}).json()["scan_id"]
    other = add(client, printing={**PRINTING, "language": "DE", "set_code": "LOB-DE001"})
    assert other.status_code == 201

    def ids(**params):
        return [one["scan_id"] for one in client.get(f"{API}/card-scans", params=params).json()["items"]]
    assert ids(file=FILE, key=key) == ids(language="EN") == ids(set_code="lob-001") == [linked]
    assert ids(language="DE", rarity="Ultra Rare") == [other.json()["scan_id"]]
    assert ids(card_id=2) == ids(first_edition="true") == ids(state="open") == []
    assert client.get(f"{API}/card-scans?limit=1").json()["total"] == 2


def test_a_repeated_upload_adds_one_scan(client, store):  # noqa: F811
    assert add(client, scan_id="ab" * 16).json() == add(client, scan_id="ab" * 16).json()
    assert client.get(f"{API}/card-scans").json()["total"] == 1


@pytest.mark.parametrize("fields, code", [
    ({"card_id": "99"}, 404), ({"card_id": "x"}, 422), ({"scan_id": "../x"}, 422), ({"captured_at": "yesterday"}, 422),
    ({"printing": "{"}, 422), ({"link": "[]"}, 422), ({"quality": "great"}, 422),
    ({"printing": {**PRINTING, "rarity": "Common"}}, 422), ({"printing": {**PRINTING, "language": None}}, 422),
    ({"link": {"file": FILE, "key": "none"}}, 422),
])
def test_what_does_not_fit_is_refused_and_nothing_is_kept(client, store, fields, code):  # noqa: F811
    assert add(client, **fields).status_code == code
    assert store.all() == []


@pytest.mark.parametrize("change", [{"set_code": "LOB-DE001"}, {"language": "JP"}, {"language": "Klingon"}, {"image_id": 424242}])
def test_an_impossible_printing_is_refused(client, store, start, change):  # noqa: F811
    printing = {**PRINTING, **change}
    answer = add(client, printing=printing)
    assert (answer.status_code, answer.json()["code"], answer.json()["field"]) == (422, "contradiction", "printing")
    scan = add(client).json()["scan_id"]
    answer = client.put(f"{API}/card-scans/{scan}/printing", json={"card_id": 1, "printing": printing})
    assert answer.json()["code"] == "contradiction"


@pytest.mark.parametrize("change", [{"set_code": "LOB-DE001", "language": "DE"}, {"set_code": "LOB-G001", "language": "DE"},
                                    {"set_code": "LOB-AE001"}, {"image_id": 1001}, {"image_id": None}])
def test_a_printing_that_can_exist_is_not(client, store, change):  # noqa: F811
    assert add(client, printing={**PRINTING, **change}).status_code == 201


def test_a_printing_the_owner_has_entered_is_never_refused(client, store, start):  # noqa: F811
    start(entry(1, language="JP"))
    assert add(client, printing={**PRINTING, "language": "JP"}).status_code == 201


def test_no_picture_and_too_large(client, store, monkeypatch):  # noqa: F811
    assert client.post(f"{API}/card-scans", data={"card_id": "1"}, files={"x": b""}).json()["code"] == "picture_missing"
    assert client.post(f"{API}/card-scans", json={}).status_code == 400
    assert add(client, content=b"no picture").json()["code"] == "scan_refused"
    monkeypatch.setattr(routes_pictures, "MAX_PICTURE_BYTES", 10)
    assert add(client, content=b"x" * 70_000).status_code == 413


def test_the_picture_is_private_and_can_be_downloaded(client, store):  # noqa: F811
    scan_id = add(client).json()["scan_id"]
    small = client.get(f"{API}/card-scans/{scan_id}/picture?size=small")
    assert small.headers["content-type"] == "image/webp" and small.headers["cache-control"].startswith("private")
    full = client.get(f"{API}/card-scans/{scan_id}/picture?download=true")
    assert len(full.content) > len(small.content) and full.headers["content-disposition"].endswith('.webp"')
    assert client.get(f"{API}/card-scans/{'0' * 32}/picture").status_code == 404
    assert client.get(f"{API}/card-scans/..%2f..%2fmain/picture").status_code in (404, 422)


def test_settling_an_open_scan_linking_deleting_and_bringing_back(client, store, start, old):  # noqa: F811
    box, played = start(entry(), entry(condition="Played", language="DE"))
    store.save(old(), match("open"), 1)
    [scan] = client.get(f"{API}/card-scans?state=open").json()["items"]
    url = f"{API}/card-scans/{scan['scan_id']}"
    settled = client.put(f"{url}/printing", json={"card_id": 1, "printing": PRINTING}).json()
    assert settled["state"] == "assigned" and settled["link"]["key"] == box and settled["decided_by"] == "person"
    assert client.put(f"{url}/link", json={"file": FILE, "key": played}).json()["code"] == "other_printing"
    before = client.get("/api/v1/card-scans").json()["items"]
    moved = client.put(f"{url}/link", json={"file": FILE, "key": played, "other_printing": True}).json()
    assert moved["link"]["key"] == played and moved["printing"] != before[0]["printing"]
    assert client.post("/api/v1/card-scans/undo", json={"correlation_id": moved["undo_id"]}).status_code == 200
    assert client.get("/api/v1/card-scans").json()["items"] == before
    assert client.put(f"{url}/link", json={"file": FILE}).status_code == 422
    assert client.put(f"{url}/link", json={"file": None}).json()["link"] is None
    assert client.put(f"{url}/link", json={"file": FILE, "key": box}).status_code == 200
    assert client.delete(url).json()["deleted_at"]
    assert client.get(f"{API}/card-scans").json()["total"] == 0
    assert len(client.get(f"{API}/card-pictures/1").json()["deleted_scans"]) == 1
    assert client.post(f"{url}/bring-back").json()["deleted_at"] is None
    line = next(one for one in history("card_scan") if one["action"] == "restore")
    assert client.post(f"{API}/card-scans/undo", json={"correlation_id": line["correlation_id"]}).json()["total"] == 1
    assert client.post(f"{API}/card-scans/undo", json={"correlation_id": "none"}).status_code == 404


# --------------------------------------------------------------------------- artworks


@pytest.fixture
def catalog(monkeypatch, pictures):
    card = card_with(("LOB-EN001", "Ultra Rare", 1), ("LOB-EN001", "Rare", 1))
    use_cards(monkeypatch, card)

    async def save(cards, language="en", **options):
        pass
    monkeypatch.setattr(common.ygo_service, "save_card_database", save)
    calls = SimpleNamespace(added=[], changed=[], error=None)

    async def add_variant(card_id, **values):
        if calls.error:
            raise calls.error
        calls.added.append(values)
        return SimpleNamespace(variant_id="new")

    async def update_variant(card_id, variant_id, **values):
        calls.changed.append((variant_id, values))
        return True
    monkeypatch.setattr(common.ygo_service, "add_card_variant", add_variant)
    monkeypatch.setattr(common.ygo_service, "update_card_variant", update_variant)
    calls.folder = pictures.folder
    return calls


def artwork(client, files=None, **fields):  # noqa: F811
    return client.post(f"{API}/db/cards/1/artworks", data={"variant_id": "v0", **fields},
                       files=files or {"file": ("a.png", picture(), "image/png")})


def test_a_new_artwork_becomes_a_printing_of_its_own(client, catalog):  # noqa: F811
    body = artwork(client).json()
    assert body["variant_id"] == "new" and catalog.changed == []
    assert catalog.added == [{"set_name": "S", "set_code": "LOB-EN001", "set_rarity": "Ultra Rare",
                              "set_rarity_code": None, "image_id": body["picture_id"]}]
    assert sorted(path.name for path in catalog.folder.iterdir()) == [
        f"{body['picture_id']}.jpg", f"{body['picture_id']}_high.jpg"]
    assert body["picture_id"] in card_pictures.OWN_IDS


def test_or_it_replaces_the_one_of_the_printing(client, catalog):  # noqa: F811
    body = artwork(client, replace="true").json()
    assert body["variant_id"] == "v0" and catalog.added == []
    assert catalog.changed[0][0] == "v0" and catalog.changed[0][1]["image_id"] == body["picture_id"]


def test_from_a_link_with_another_one_for_the_large_view(client, catalog, monkeypatch):  # noqa: F811
    asked = []

    async def fetch(url):
        asked.append(url)
        return picture("blue" if "large" in url else "red")
    monkeypatch.setattr(routes_pictures, "fetch_picture", fetch)
    assert artwork(client, files={"x": b""}, link="https://a.example/small", large_link="https://a.example/large").status_code == 201
    assert asked == ["https://a.example/small", "https://a.example/large"]


@pytest.mark.parametrize("files, fields, field", [
    (None, {"variant_id": "other"}, "variant_id"), ({"x": b""}, {}, "file"),
    ({"file": ("a.png", b"<svg/>")}, {}, "file"), ({"file": ("a.png", picture(size=(50, 50)))}, {}, "file"),
    ({"x": b""}, {"link": "http://127.0.0.1/a.png"}, "link"), ({"x": b""}, {"link": "file:///etc/passwd"}, "link"),
])
def test_what_is_wrong_is_said_at_its_field_and_leaves_no_file(client, catalog, files, fields, field):  # noqa: F811
    answer = artwork(client, files, **fields)
    assert answer.status_code == 422 and answer.json()["field"] == field
    assert list(catalog.folder.iterdir()) == [] and catalog.added == []


def test_a_failure_of_the_catalog_leaves_no_file(client, catalog):  # noqa: F811
    from src.services.catalog_duplicates import DuplicatePasscodeError
    catalog.error = DuplicatePasscodeError.__new__(DuplicatePasscodeError)
    assert artwork(client).status_code == 409
    assert list(catalog.folder.iterdir()) == []


def test_two_links_share_one_time_limit(client, catalog, monkeypatch):  # noqa: F811
    import asyncio
    monkeypatch.setattr(routes_pictures, "TIMEOUT_SECONDS", 0.3)

    async def fetch(url):
        await asyncio.sleep(0.2)
        return picture()
    monkeypatch.setattr(routes_pictures, "fetch_picture", fetch)
    answer = artwork(client, files={"x": b""}, link="https://a.example/small", large_link="https://a.example/large")
    assert answer.status_code == 422 and answer.json()["code"] == "picture_not_loaded" and catalog.added == []


@pytest.mark.parametrize("noted", [True, False])
def test_a_picture_the_catalog_has_noted_already_stays(client, catalog, monkeypatch, noted):  # noqa: F811
    """The local changes are written before the catalog file; the printing comes back from them."""
    seen = {}

    async def add_variant(card_id, **values):
        seen["image_id"] = values["image_id"]
        raise OSError("disk full")
    monkeypatch.setattr(common.ygo_service, "add_card_variant", add_variant)
    monkeypatch.setattr(common.ygo_service, "get_overlay", lambda: {"languages": {"en": {"cards": {"1": {"variants": {
        "new": {"op": "add", "data": {"image_id": seen["image_id"] if noted else 5}}}}}}}})
    with pytest.raises(OSError):
        artwork(client)
    assert (len(list(catalog.folder.iterdir())) == 2) == noted


def test_every_rarity_in_an_older_file_name_is_still_read():
    """Files on people's disks keep Yugipedia's short forms, which are not always those on the badges."""
    for short in ("C SP SSP R SR UR ScR UtR GR GUR GScR PGR PlR PlScR PScR QCScR StR CR SFR SHR MSR PR UPR GGR 10000ScR DNPR DRPR "
                  "DSPR DUPR PUR PCR UScR EScR NPR SPR ScPR").split():
        assert card_pictures.printed_card(f"BlueEyes-LOB-EN-{short}-1E.png").rarity == short
    assert card_pictures.printed_card("BlueEyes-LOB-EN-XX-1E.png") is None
