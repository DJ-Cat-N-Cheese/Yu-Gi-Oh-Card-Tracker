from types import SimpleNamespace

from src.services.review_catalog import review_printings
from src.services.review_queue import ReviewItem


def printing(code, variant="one", image=123):
    return SimpleNamespace(set_code=code, set_rarity="Rare", variant_id=variant, image_id=image)


def card(*rows, cid=123, name="Sample"):
    return SimpleNamespace(id=cid, name=name, card_sets=rows)


def scan(cid=123, name="Sample", **hybrid):
    return ReviewItem(card_id=cid, name=name, language="Unknown", raw_metadata={"hybrid": hybrid})


def test_exact_detected_codes_preserve_art_and_variants_without_mutating_scan():
    item = scan(codes=["MAMO-EN022", "MAMO-ENO22"], conflict=True)
    before = item.model_dump()
    first = printing("MAMO-EN022")
    cache = {"en": [card(first, printing("MAMO-EN022", "two", None), printing("MAMO-EN023"))],
             "fr": [card(first)]}
    rows = review_printings(item, cache)
    assert {(p["variant_id"], p["image_id"]) for p in rows} == {("one", 123), ("two", None)}
    assert len(rows) == 2
    assert item.model_dump() == before
    item.set_code = "MAMO-EN024"
    assert not review_printings(item, cache)


def test_translated_title_only_and_shared_alias():
    cache = {"en": [card(printing("ABC-EN001"), printing("XYZ-EN001"))], "de": [card(name="Beispiel")]}
    item = scan(None, "BEISPIEL")
    assert [r["set_code"] for r in review_printings(item, cache)] == ["ABC-EN001", "XYZ-EN001"]
    cache["de"].append(card(cid=456, name="Beispiel"))
    assert not review_printings(item, cache)


def test_only_code_can_supply_identity_but_conflicting_known_identity_is_unsafe():
    cache = {"en": [card(printing("CORI-EN047")), card(cid=456, name="Other")]}
    item = scan(None, "Unknown Card")
    assert not review_printings(item, cache)
    item.set_code = "cori-en047"
    assert review_printings(item, cache)[0]["card_id"] == 123
    item.card_id = 456
    assert not review_printings(item, cache)
    item.card_id = 123
    item.name = "Other"
    assert not review_printings(item, cache)


def test_saved_rows_override_catalog_for_same_code_and_survive_unload():
    row = dict(set_code="CORI-EN100", image_id=123, rarity="Super Rare", variant_id="saved")
    item = scan(finish=dict(card_id=123, printings=[row]))
    cache = {"en": [card(printing("CORI-EN100"))]}
    assert review_printings(item, cache) == review_printings(item, {})
    assert [p["variant_id"] for p in review_printings(item, cache)] == ["saved"]


def test_localized_title_never_substitutes_reference_variant():
    local = dict(language="DE", title_language="DE")
    item = scan(localized=local)
    cache = {"en": [card(printing("ABC-EN001"))]}
    assert not review_printings(item, cache)
    row = dict(set_code="ABC-DE001", rarity="Rare", image_id=123, variant_id=None)
    local.update(physical_code="ABC-DE001", reference_code="ABC-EN001")
    item = scan(localized=local, finish=dict(card_id=123, printings=[row]))
    result, = review_printings(item, cache)
    assert (result["set_code"], result["language_hint"], result["variant_id"]) == ("ABC-DE001", "DE", None)
    assert result["provenance"] == "reference"


def test_mismatched_title_and_code_show_both_whole_owners_for_explicit_choice():
    from src.services.review_catalog import recommended_index, review_options
    cache = {"en": [card(printing("ABC-EN001")),
                    card(printing("XYZ-EN001", "two", 456), cid=456, name="Other")]}
    item = scan(name="Other", codes=["ABC-EN001"], conflict=True)
    item.set_code = "ABC-EN001"
    before = item.model_dump()
    rows = review_options(item, cache)
    assert [(r["card_id"], r["name"], r["set_code"], r["image_id"], r["variant_id"]) for r in rows] == [
        (123, "Sample", "ABC-EN001", 123, "one"), (456, "Other", "XYZ-EN001", 456, "two")]
    assert recommended_index(item, rows) is None
    assert item.model_dump() == before
    item.raw_metadata["hybrid"]["localized"] = {"language": "DE"}
    assert review_options(item, cache) == []


def test_saved_preview_can_use_same_live_variant_for_review_and_resolution(monkeypatch):
    import pytest
    from src.services.review_queue import _check_finish_choice
    from src.services.ygo_api import ygo_service
    from src.ui.components.uncertainty_review import _ScanChoice

    cid, code, name = 21501961, "BLGG-EN047", "Pair Bear Scare!!"
    row = dict(set_code=code, image_id=cid, rarity="New", variant_id="saved")
    item = scan(cid, name, codes=[code], finish=dict(card_id=cid, set_code=code, printings=[row]))
    item.set_code = code
    item.edition, item.first_edition = "1st Edition", True
    item.field_confidences["edition"] = 0.96
    before = item.model_dump()
    live = printing(code, "saved", cid)
    live.set_rarity = "Ultra Rare"
    cache = {"en": [card(live, cid=cid, name=name)]}
    monkeypatch.setattr(ygo_service, "_cards_cache", cache)
    choice = _ScanChoice(item)
    assert choice.row["rarity"] == "Ultra Rare"
    assert choice.edition == "1st Edition"
    _check_finish_choice(item, choice.payload())
    assert item.model_dump() == before
    for changed in [printing(code, "saved", cid + 1), printing(code, "other", cid)]:
        cache["en"] = [card(changed, cid=cid, name=name)]
        assert not _ScanChoice(item).rows
        with pytest.raises(ValueError):
            _check_finish_choice(item, choice.payload())
    cache["en"] = [card(live, printing(code, "saved", cid), cid=cid, name=name)]
    assert not _ScanChoice(item).rows  # conflicting live labels
