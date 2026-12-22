"""An import keeps what is known about the cost (11 copies, one bought for 5.00). See also test_import_values.py."""

from tests.collection_env import CODE, api_card, copies, known_cost, make, stacks
from tests.test_import_tools_ui_redesign import _StubYgoService

ENTRY = {"card_id": 1, "name": "Card 1", "set_code": CODE, "rarity": "Common", "image_id": 1, "quantity": 11,
         "condition": "Near Mint", "language": "EN", "first_edition": False, "purchase_price": 5.0, "priced_quantity": 1}


def test_applying_items_directly_keeps_the_priced_copies():
    from src.services.importers.engine import ImportEngine
    from src.services.importers.models import ImportBatchResult, ResolvedImportItem

    target = make("B")
    item = ResolvedImportItem(variant_id="v", card_name="Card 1", **{k: v for k, v in ENTRY.items() if k != "name"})
    ImportEngine(_StubYgoService([api_card()])).apply(ImportBatchResult(resolved=[item]), target, mode="ADD")
    assert (copies(target), known_cost(target), stacks(target)[0].priced_quantity) == (11, 5.0, 1)
