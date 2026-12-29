"""One stack holds at most 99,999 copies, however they are written. A file that holds more is still read and can be reduced."""

import pytest

from src.api.errors import install_error_handlers
from src.core.models import Collection, CollectionCard, CollectionEntry, CollectionVariant
from tests.api_coverage_helpers import client, env  # noqa: F401
from tests.ledger_helpers import world  # noqa: F401
from tests.test_import_drafts import imports, mode_view  # noqa: F401

API = "/api/v1/collections/Main.json"
SAID = "At most 99,999 copies of one stack"


@pytest.fixture
def web(client, env):  # noqa: F811
    install_error_handlers(client.app)
    client.app.middleware_stack = None  # the client has built it already
    assert client.post("/api/v1/collections", json={"name": "Main"}).status_code == 201

    def batch(*operations):
        return client.post(f"{API}/batch", json={"operations": [
            {"card_id": 1, "set_code": "LOB-001", "rarity": "Ultra Rare", **one} for one in operations]})

    def stack():
        cards = env.pm.load_collection("Main.json").cards
        return [e.quantity for c in cards for v in c.variants for e in v.entries]

    return batch, stack


def test_more_copies_than_one_stack_holds_are_refused(web):
    batch, stack = web
    answer = batch({"op": "add", "quantity": 100_000})
    assert (answer.status_code, SAID in answer.text, stack()) == (422, True, []), answer.text
    assert batch({"op": "add", "quantity": 99_999}).status_code == 200
    for more in ({"op": "add", "quantity": 1}, {"op": "set", "quantity": 100_000}):
        answer = batch(more)
        assert (answer.status_code, SAID in answer.text, stack()) == (422, True, [99_999]), answer.text


def test_a_file_that_holds_more_is_read_and_can_be_reduced(web, env):  # noqa: F811
    batch, stack = web
    env.pm.save_collection(Collection(name="Main", cards=[CollectionCard(card_id=1, name="One", variants=[CollectionVariant(
        variant_id="v", set_code="LOB-001", rarity="Ultra Rare", entries=[CollectionEntry(quantity=200_000)])])]), "Main.json")
    assert batch({"op": "add", "quantity": 1, "variant_id": "v"}).status_code == 422
    assert batch({"op": "set", "quantity": 150_000, "variant_id": "v"}).status_code == 200
    assert stack() == [150_000]


@pytest.mark.parametrize("copies", [100_000, 99_996])  # alone too many, or too many with the four that are there
def test_an_import_says_on_the_row_that_it_is_too_many(imports, copies):  # noqa: F811
    view = mode_view(imports, "add", "Test Dragon,TDE-EN001,{n},1st,Box,2.00", n=copies)
    row = view.plan.rows[0]
    assert (row.status, SAID in row.reason) == ("needs_decision", True), row.reason
