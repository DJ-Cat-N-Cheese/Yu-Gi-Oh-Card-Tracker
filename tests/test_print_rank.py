from types import SimpleNamespace as NS

import pytest

from src.services.scanner.hybrid import Catalog, Evidence


def catalog():
    def card(cid, name, codes):
        rows = [NS(set_code=c, set_rarity="Common", image_id=cid, variant_id=c) for c in codes]
        return NS(id=cid, name=name, card_sets=rows, desc="")
    return Catalog({"en": [card(123, "Professor of Frost", ["ABC-EN029", "XYZ-EN004"]),
                           card(234, "Thunder Cat", ["ABC-EN022"])]})


def match(heading="Professor of Frost", serial="00000123", code="ABC-EN029", prior=None):
    ev = Evidence(catalog(), [[heading, serial], [code]])
    if prior:
        ev.add_frame(prior)
    report = {}
    ev.fuse(report)
    return report["match_result"]


@pytest.mark.parametrize("heading", ["Professor of Frost", "Professor of Frost PE"])
def test_identity_constrains_candidates_before_code_retry(heading):
    result = match(heading, prior=[["Professor of Frost"], ["ABC-EN022"]])
    hybrid = result["hybrid"]
    assert hybrid["ranked_print"] == "ABC-EN029" and hybrid["ranked_print_auto"]
    assert hybrid["conflict"] and not result["auto_accept"]
    assert hybrid["choices"][0] == "Professor of Frost"


@pytest.mark.parametrize("prior", [
    [["Thunder Cat"], ["ABC-EN022"]], [["00000234"], ["ABC-EN022"]],
    [[], ["XYZ-EN004"]], [[], ["ABC-DE029"]], [[], ["ABC-EN123"]],
])
def test_genuine_conflicts_not_ranked(prior):
    assert "ranked_print" not in match(prior=prior)["hybrid"]


def test_no_serial_no_verification():
    assert not match(serial="")["hybrid"]["ranked_print_auto"]


def test_family_hint_never_becomes_a_read():
    result = match(code="ABC-EN099")
    assert result["hybrid"]["catalog_print_hint"] == "ABC-EN029"
    assert "ranked_print" not in result["hybrid"]
    assert not result["suggestion"]["set_code"]


def test_display_prefers_foreground_without_hiding_other_owner():
    from src.services.review_catalog import recommended_index, review_options
    from src.services.review_queue import ReviewItem
    ev = match(code="ABC-EN029 ABC-EN022")["hybrid"]
    item = ReviewItem(card_id=123, name="Professor of Frost", language="Unknown", raw_metadata={"hybrid": ev})
    rows = review_options(item, {"en": [NS(id=i, name=n, card_sets=[
        NS(set_code=c, set_rarity="Common", image_id=i, variant_id=c)])
        for i, n, c in [(234, "Thunder Cat", "ABC-EN022"), (123, "Professor of Frost", "ABC-EN029")]]})
    assert len(rows) == 2
    assert rows[recommended_index(item, rows)]["card_id"] == 123
    assert item.set_code is None and item.status == "pending"


def test_family_hint_proposes_review_only_and_never_breaks_rarity_tie():
    from src.services.review_catalog import recommended_index
    from src.services.review_queue import ReviewItem
    ev = match(code="ABC-EN099")["hybrid"]
    item = ReviewItem(card_id=123, name="Professor of Frost", language="Unknown", raw_metadata={"hybrid": ev})
    rows = [dict(card_id=123, name=item.name, set_code=c, language_hint="EN", rarity="Common")
            for c in ["XYZ-EN004", "ABC-EN029"]]
    assert recommended_index(item, rows) == 1
    assert recommended_index(item, rows + [dict(rows[1], rarity="Rare")]) is None
    assert item.set_code is None


def test_repeated_rival_code_does_not_accumulate_points():
    ev = Evidence(catalog(), [["Professor of Frost PE", "00000123"], ["ABC-EN029"]])
    for _ in range(10):
        ev.add_frame([["Professor of Frost"], ["ABC-EN022"]])
    report = {}
    ev.fuse(report)
    detail = report["match_result"]["hybrid"]
    assert detail["identity_points"] == [(123, 12), (234, 3)]
    assert detail["identity_margin"] == 9


def test_localized_exact_title_and_code_preserve_reference_options_only():
    from src.services.review_catalog import recommended_index, review_options
    from src.services.review_queue import ReviewItem
    ev = dict(signals=["title"], codes=["ABC-DE023"], conflict=True,
              localized=dict(language="DE", title_language="DE"))
    item = ReviewItem(card_id=123, name="Test", language="DE", raw_metadata={"hybrid": ev})
    sets = [NS(set_code="ABC-EN023", set_rarity=r, image_id=123, variant_id=r) for r in ("Rare", "Common")]
    cache = {"en": [NS(id=123, name="Test", card_images=[], card_sets=sets)]}
    rows = review_options(item, cache)
    assert len(rows) == 2 and recommended_index(item, rows) is None
    assert all(r["set_code"] == "ABC-DE023" and r["variant_id"] is None
               and r["provenance"] == "reference" for r in rows)
    for token in ("ABC-G023", "ABC-FR023", "ABC-DE02", "ABC-DE024"):
        item.raw_metadata["hybrid"]["codes"] = [token]
        assert not review_options(item, cache)


@pytest.mark.parametrize("codes", [[], ["ABC-DE023"]])
@pytest.mark.parametrize("index", [0, 1])
def test_localized_reference_round_trip(codes, index, monkeypatch, tmp_path):
    from unittest.mock import MagicMock
    from src.services.review_queue import ReviewItem, ReviewQueueService
    from src.services.ygo_api import ygo_service
    from src.ui.components.uncertainty_review import _ScanChoice
    from src.ui.scan import ScanPage
    from src.core.models import Collection

    ev = dict(signals=["title"], codes=codes, localized=dict(language="DE", title_language="DE"))
    item = ReviewItem(card_id=123, name="Test", language="DE", raw_metadata={"hybrid": ev})
    sets = [NS(set_code="ABC-EN023", set_rarity=r, image_id=123, variant_id=r) for r in ("Rare", "Common")]
    monkeypatch.setattr(ygo_service, "_cards_cache", {"en": [NS(id=123, name="Test", card_images=[], card_sets=sets)]})
    choice = _ScanChoice(item)
    assert choice.index is None and len(choice.rows) == 2
    choice.choose(index)
    choice.edition = "1st Edition"
    assert choice.row["display_image_id"] == 123 and choice.row["image_id"] is None
    queue = ReviewQueueService(storage_path=tmp_path / "review.json")
    queue._state.items = [item]
    result = queue.resolve_item(item.id, manual_override=choice.payload())
    page = ScanPage.__new__(ScanPage)
    page.slot_tracker = MagicMock()
    page._update_entry_timestamp = MagicMock()
    page.recent_collection = Collection(name="test")
    assert page._apply_review_resolution(result, "ADD")
    variant = page.recent_collection.cards[0].variants[0]
    assert variant.set_code == "ABC-DE023" and variant.entries[0].language == "DE"
    assert variant.rarity == choice.row["rarity"]
    assert page._apply_review_resolution(result, "REMOVE")


@pytest.mark.parametrize("other_owner", [123, 234])
def test_never_fold_an_alias_listed_for_any_card(other_owner):
    db = catalog()
    alias = "ABC-ENO29"
    db.prints[alias].add((other_owner, "Rare", other_owner, "other"))
    db.codes_by_card[other_owner].add(alias)
    evidence = Evidence(db, [["Professor of Frost", "00000123"], ["ABC-EN029"]])
    evidence.add_frame([[], [alias]])
    assert not evidence.print_rank.resolve(evidence, 123).get("ranked_print_auto")
