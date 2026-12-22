"""The own picture of a sealed product: from an old storage, added, replaced, removed. Names and pictures are invented."""

import os

import pytest

from src.api import common, routes_storage
from src.core.models import Collection, StorageDefinition
from src.services import storage as storage_module
from src.services.sealed.openings import OpeningService
from src.services.sealed.products import ProductInput
from tests.api_coverage_helpers import picture
from tests.ledger_helpers import world  # noqa: F401
from tests.test_ledger_api import api, ok  # noqa: F401

PNG, JPG = picture(), picture("JPEG")
OLD = "Test Display-0123456789ab.jpg".replace(" ", "-")


@pytest.fixture
def folder(world, tmp_path, monkeypatch):  # noqa: F811
    made = tmp_path / "collections" / "storage"
    made.mkdir(parents=True)
    (made / OLD).write_bytes(JPG)
    monkeypatch.setattr(storage_module, "STORAGE_IMG_DIR", str(made))
    monkeypatch.setattr(common, "persistence_manager", lambda: world.store)
    world.store.save_collection(Collection(name="main", storage_definitions=[
        StorageDefinition(name="Test Display", type="Sealed Product", image_path=OLD), StorageDefinition(name="Box")]), "main.json")
    return made


@pytest.fixture
def send(api, world):  # noqa: F811
    """The helper of the other tests sends JSON; a picture is the raw body."""
    from fastapi.testclient import TestClient

    import main
    from src.services import auth_middleware

    secret = auth_middleware.api_key_service.create_key("pictures", "write").key
    client = TestClient(main.app)
    return lambda method, product, content=None, key=None: client.request(
        method, f"/api/v1/sealed/products/{product}/image", content=content,
        headers={"Authorization": f"Bearer {secret}", **({"Content-Type": "image/png"} if content else {}), **({"Idempotency-Key": key} if key else {})})


def convert(api, **more):  # noqa: F811
    return ok(api("POST", "/sealed/old-storages/convert", {"collection": "main.json", "storage": "Test Display", "quantity": 1,
                                                           "new_product": {"name": "Test Display", "type": "booster_box"}, **more}), 201)


def test_the_photo_of_a_storage_comes_along_and_goes_back(world, folder, api, send):  # noqa: F811
    assert ok(api("GET", "/sealed/old-storages", scope="read"))["storages"][0]["image_path"] == OLD
    done = convert(api)
    product = done["product"]["product"]
    assert product["picture"] == OLD and send("GET", product["id"]).content == JPG
    ok(api("POST", "/undo", {"operation_id": done["operation_id"]}))
    assert world.store.load_collection("main.json").storage_definitions[0].image_path == OLD and (folder / OLD).read_bytes() == JPG


def test_an_existing_product_takes_the_photo_only_if_it_has_none(world, folder, api, send):  # noqa: F811
    product = world.product(name="Test Display")
    done = convert(api, new_product=None, product_id=product)
    assert done["product"]["product"]["picture"] == OLD and not done["warnings"]
    ok(api("POST", "/undo", {"operation_id": done["operation_id"]}))
    own = ok(send("POST", product, PNG))["product"]["product"]["picture"]
    done = convert(api, new_product=None, product_id=product)
    assert done["product"]["product"]["picture"] == own and "keeps the picture it has" in done["warnings"][0]
    assert OLD in world.products.pictures() and (folder / OLD).exists()


def test_added_replaced_removed_and_undone(world, folder, api, send):  # noqa: F811
    product = world.product()
    assert send("GET", product).status_code == 404
    first = ok(send("POST", product, PNG, key="a"))
    assert ok(send("POST", product, PNG, key="a"))["replayed"] and send("GET", product).content == PNG
    second = ok(send("POST", product, JPG))
    assert send("GET", product).content == JPG
    gone = ok(send("DELETE", product))
    assert gone["product"]["product"]["picture"] is None and send("GET", product).status_code == 404
    ok(api("POST", "/undo", {"operation_id": gone["operation_id"]}))
    ok(api("POST", "/undo", {"operation_id": second["operation_id"]}))
    assert world.products.get(product).picture == first["product"]["product"]["picture"] and send("GET", product).content == PNG
    assert send("POST", product, b"no picture").status_code == send("POST", product, PNG[:-40]).status_code == 400 and send("POST", "sp-none", PNG).status_code == 404


def test_another_change_keeps_the_picture_and_is_no_conflict_with_it(world, folder, api, send):  # noqa: F811
    product = world.product()
    seen = ok(api("GET", f"/sealed/products/{product}"))["revision"]
    picture = ok(send("POST", product, PNG))["product"]["product"]["picture"]
    world.products.update(product, ProductInput(name="Other name", type="booster_box", set_codes=["TDE"]), revision=seen)
    ok(api("PATCH", f"/sealed/products/{product}", {"note": "Shelf"}))
    assert (world.products.get(product).name, world.products.get(product).picture) == ("Other name", picture)


def test_an_open_copy_shows_the_picture_the_product_has_now(world, folder, api, send):  # noqa: F811
    opening = world.running_box()
    product = world.view(opening).transaction.open.plan["product_id"]
    assert ok(api("GET", f"/openings/{opening}"))["picture"] is None
    picture = ok(send("POST", product, PNG))["product"]["product"]["picture"]
    assert ok(api("GET", f"/openings/{opening}"))["picture"] == picture == OpeningService(world.ledger).view(opening).picture


def test_no_picture_of_a_product_is_ever_cleaned_up(world, folder, api, send):  # noqa: F811
    product = convert(api)["product"]["product"]["id"]
    replaced = ok(send("POST", product, PNG))["product"]["product"]["picture"]
    ok(send("DELETE", product))
    (folder / "Unused-0123456789ab.png").write_bytes(PNG)
    for name in os.listdir(folder):
        os.utime(folder / name, (1, 1))
    routes_storage._put_aside(None)
    assert sorted(os.listdir(folder)) == sorted([OLD, replaced])


def test_only_a_file_of_the_folder_is_sent(world, folder, send):  # noqa: F811
    product = world.product()
    (folder.parent / "secret.txt").write_text("secret")
    for name in ("../secret.txt", "", "missing.png"):
        world.products.set_picture(product, name)
        assert send("GET", product).status_code == 404
