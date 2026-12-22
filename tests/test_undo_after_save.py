"""A quantity that is set is logged as the difference, so that its undo restores the quantity from before."""

import pytest

from src.core.models import Collection
from tests.api_coverage_helpers import client, env  # noqa: F401


def _qty(col):
    return sum(e.quantity for c in col.cards for v in c.variants for e in v.entries)


def test_set_is_logged_as_the_difference_so_undo_restores_the_previous_quantity(client, env):
    """5 -> SET 10 -> undo -> 5: the API writes the SET as ADD 5, so its undo restores 5."""
    from src.services.undo_service import UndoService

    env.pm.save_collection(Collection(name="Main"), "main.json")
    card = {"card_id": 1, "set_code": "LOB-001", "rarity": "Ultra Rare"}
    assert client.post("/api/v1/collections/main.json/cards", json={**card, "quantity": 5}).status_code == 201
    assert client.patch("/api/v1/collections/main.json/cards/1", json={**card, "quantity": 10}).status_code == 200
    history = client.get("/api/v1/collections/main.json/changelog").json()
    assert [(e["action"], e["quantity"]) for e in history][-1] == ("ADD", 5)
    col = env.pm.load_collection("main.json")
    assert _qty(col) == 10
    UndoService.apply_inverse(col, history[-1])
    assert _qty(col) == 5


def test_set_to_lower_quantity_is_a_removal_and_legacy_set_is_refused():
    from src.services.undo_service import LEGACY_SET_MESSAGE, as_logged_change, revert_quantity

    assert as_logged_change("SET", 3, 5) == ("REMOVE", 2)
    assert as_logged_change("SET", 5, 5) is None
    assert as_logged_change("ADD", 2, 7) == ("ADD", 2)
    assert revert_quantity({"action": "REMOVE", "quantity": 2}) == 2
    with pytest.raises(ValueError, match="cannot be undone"):
        revert_quantity({"action": "SET", "quantity": 10})
    assert "previous" in LEGACY_SET_MESSAGE
