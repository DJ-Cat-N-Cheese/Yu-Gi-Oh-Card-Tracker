"""Which line of the catalog an id means. All cards are invented."""

from types import SimpleNamespace

from src.core.models import ApiCard
from src.core.utils import generate_variant_id
from src.services.market_values import CardRef
from src.services.printing_ids import PrintingIds
from src.services.shown_price import as_in_catalog


def card(*lines, images=(7, 8)):
    return ApiCard(id=7, name="Test Card", type="Normal Monster", frameType="normal", desc="", race="Dragon",
                   card_images=[{"id": one, "image_url": "a", "image_url_small": "b"} for one in images],
                   card_sets=[{"variant_id": name, "set_name": "Set", "set_code": code, "set_rarity": rarity, "image_id": image} for name, code, rarity, image in lines])


def ids(*lines):
    service = SimpleNamespace(times_shown={"en": 1}, now=card(*lines), get_card=lambda number, language="en": service.now if number == 7 else None)
    return PrintingIds(lambda: service), service


def made(code="AAA-EN001", rarity="Rare", image=None):
    return generate_variant_id(7, code, rarity, image)


def test_ids_made_with_and_without_the_picture_mean_the_same_line():
    known, _ = ids(("main", "AAA-EN001", "Rare", 7), ("other", "AAA-EN001", "Rare", 8), ("gold", "AAA-EN001", "Gold Rare", None))
    assert [known.of(7, made(image=image)) for image in (None, 7, 8)] == ["main", "main", "other"]
    assert known.of("7", made(rarity="gold rare", image=7)) == "gold"
    assert known.of(7, "gold") == "gold"
    unknown = made(rarity="Gold Rare", image=99)
    assert known.of(7, unknown) == unknown and known.of(8, unknown) == unknown  # another artwork, another card


def test_a_copy_without_a_number_is_the_main_artwork_whatever_comes_first():
    first = card(("other", "AAA-EN001", "Rare", 8), ("main", "AAA-EN001", "Rare", 7))
    assert as_in_catalog(first, CardRef(7, "AAA-DE001", "rare", None, "x")).variant_id == "main"


def test_a_changed_catalog_is_noticed():
    known, service = ids(("before", "AAA-EN001", "Rare", None))
    assert known.of(7, made()) == "before"
    service.now, service.times_shown = card(("after", "AAA-EN001", "Rare", None)), {"en": 2}
    assert known.of(7, made()) == "after"
