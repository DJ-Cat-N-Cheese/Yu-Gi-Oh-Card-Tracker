"""Every format that can carry a collection keeps what is known about its cost (11 copies, one bought for 5.00)."""

import csv
import io
import json

import pytest
import yaml

from src.services.import_session import ImportSession
from src.services.review_queue import ReviewQueueService, ReviewResolution
from tests.page_env import CODE, api_card, copies, known_cost, make, owned, stacks
from tests.test_import_tools_ui_redesign import _sample_cards, _StubYgoService

START = make("A", owned(1, {"quantity": 11, "purchase_price": 5.0, "priced_quantity": 1}))
ENTRY = {"card_id": 1, "name": "Card 1", "set_code": CODE, "rarity": "Common", "image_id": 1, "quantity": 11,
         "condition": "Near Mint", "language": "EN", "first_edition": False, "purchase_price": 5.0, "priced_quantity": 1}


def as_csv(delimiter=","):
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(ENTRY), delimiter=delimiter)
    writer.writeheader()
    writer.writerow(ENTRY)
    return buffer.getvalue()


FORMATS = {
    "backup.json": lambda: json.dumps(START.model_dump(mode="json")),
    "backup.yaml": lambda: yaml.safe_dump(START.model_dump(mode="json")),
    "scans.json": lambda: json.dumps([ENTRY]),
    "cards.csv": as_csv,
    "cards.tsv": lambda: as_csv("\t"),
}


@pytest.mark.parametrize("mode", ["ADD", "REPLACE"])
@pytest.mark.parametrize("name", FORMATS)
def test_the_known_cost_survives_a_re_import(name, mode):
    session = ImportSession(_StubYgoService([api_card()]), ReviewQueueService(storage_path=None, auto_save=False))
    target = make("B", owned(1, {"quantity": 2, "purchase_price": 3.0}))
    options = {"preset": "custom"} if name.endswith("sv") else {}
    summary = session.stage_input(FORMATS[name]().encode(), filename=name, target_collection=target, **options)
    assert summary.auto_matched_count == 1, session.unparsed_lines
    assert session.commit(target, mode=mode, collection_filename="b.json").committed
    expected = {"ADD": (13, 11.0), "REPLACE": (11, 5.0)}[mode]
    assert (copies(target), known_cost(target)) == expected


def test_the_known_cost_survives_the_review_queue():
    session = ImportSession(_StubYgoService(_sample_cards()), ReviewQueueService(storage_path=None, auto_save=False))
    unclear = {**ENTRY, "card_id": None, "name": "Ash Blossom & Joyous Spring", "set_code": "RA01-EN008", "rarity": ""}
    session.stage_input(json.dumps([unclear]).encode(), filename="scans.json")
    (item,) = session.get_pending_review_items()
    session.on_review_resolved([ReviewResolution(item_id=item.id, card_id=14558127, name=item.name,
                                                 set_code="RA01-EN008", rarity="Super Rare", quantity=11,
                                                 source="import")])
    target = make("B")
    assert session.commit(target, mode="ADD", collection_filename="b.json", acknowledge_unresolved=True).committed
    assert (copies(target), known_cost(target)) == (11, 5.0)


def test_applying_items_directly_keeps_the_priced_copies():
    from src.services.importers.engine import ImportEngine
    from src.services.importers.models import ImportBatchResult, ResolvedImportItem

    target = make("B")
    item = ResolvedImportItem(variant_id="v", card_name="Card 1", **{k: v for k, v in ENTRY.items() if k != "name"})
    ImportEngine(_StubYgoService([api_card()])).apply(ImportBatchResult(resolved=[item]), target, mode="ADD")
    assert (copies(target), known_cost(target), stacks(target)[0].priced_quantity) == (11, 5.0, 1)
