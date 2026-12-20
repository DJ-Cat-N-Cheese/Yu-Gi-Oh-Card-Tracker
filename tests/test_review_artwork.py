from io import BytesIO
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from src.core.models import ApiCard
from src.services import review_artwork, ygo_api
from src.services.image_manager import image_manager
from src.services.review_catalog import review_options, recommended_index
from src.services.review_queue import ReviewItem, ReviewQueueService


@pytest.mark.asyncio
@pytest.mark.parametrize("upload", [False, True])
async def test_report_artwork_preserves_existing_print_and_frozen_review(tmp_path, monkeypatch, upload):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ygo_api, "DB_DIR", str(tmp_path))
    monkeypatch.setattr(image_manager, "images_dir", str(tmp_path))
    card = ApiCard(id=123, name="Test", type="Monster", frameType="normal", desc="Example",
                   card_images=[dict(id=i, image_url="https://example.test/a.jpg",
                                     image_url_small="https://example.test/s.jpg") for i in [123, 124]],
                   card_sets=[dict(set_name="Legend", set_code="ABC-EN001", set_rarity="Rare",
                                   card_image_id=123, variant_id="original")])
    service = ygo_api.YugiohService()
    service._cards_cache["en"] = [card]
    service.load_card_database = AsyncMock(return_value=[card])
    monkeypatch.setattr(ygo_api, "ygo_service", service)
    frozen = dict(set_code="ABC-EN001", rarity="Rare", image_id=123, variant_id="original")
    item = ReviewItem(card_id=123, name="Test", set_code="ABC-EN001", language="EN",
                      raw_metadata={"hybrid": {"finish": {"card_id": 123, "printings": [frozen]}}})
    row, = review_options(item, service._cards_cache)
    with pytest.raises(ValueError):
        await review_artwork.add_reference(service, row, 999)
    data = None
    if upload:
        raw = BytesIO()
        Image.new("RGB", (200, 300)).save(raw, "PNG")
        data = review_artwork.prepare_reference(raw.getvalue())
    image = await review_artwork.add_reference(service, row, 124, upload=data)
    if upload:
        assert (tmp_path / f"{image}.jpg").read_bytes() == data
    assert service.overlay.exists()
    assert len(service.lookup_by_exact_set_code("ABC-EN001")) == 2
    rows = review_options(item, service._cards_cache)
    assert len(rows) == 2 and recommended_index(item, rows) is None
    assert {r["image_id"] for r in rows} == {123, image}
    chosen = next(r for r in rows if r["image_id"] == image)
    queue = ReviewQueueService(tmp_path / "queue.json")
    queue._state.items = [item]
    payload = {k: chosen[k] for k in ("name", "card_id", "variant_id", "image_id", "set_code", "rarity")}
    payload.update(language="EN", edition="1st Edition", first_edition=True)
    with pytest.raises(ValueError):
        queue.resolve_item(item.id, manual_override=dict(payload, variant_id="original"))
    queue.resolve_item(item.id, manual_override=payload)
    assert queue.get_item(item.id).resolution.image_id == image
    assert card.card_sets[0].image_id == 123


def test_reject_invalid_reference():
    with pytest.raises(OSError):
        review_artwork.prepare_reference(b"bad")
