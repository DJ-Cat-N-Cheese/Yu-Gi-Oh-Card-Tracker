"""One-item catalog confirmation must keep the queue's existing validation and undo."""

import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import pytest

from src.services.review_queue import ReviewQueueService
from src.ui.components import uncertainty_review as panel


def printing(code="BOX1-EN041", rarity="Ultra Rare", variant="u1", art=123):
    return NS(set_code=code, set_rarity=rarity, image_id=art, variant_id=variant, set_name="Example")


@pytest.fixture
def review(monkeypatch, review_ui):
    async def inline(fn, *args):
        return fn(*args)

    monkeypatch.setattr(panel.run, "io_bound", inline)
    monkeypatch.setattr(panel, "card_printings", lambda *_: [])
    monkeypatch.setattr(panel.ui, "notify", lambda *_, **kw: None)

    def setup(rows, *, code="BOX1-EN041", prior_conflict=False, **extra):
        card = NS(id=123, name="Test Knight", card_sets=rows)
        monkeypatch.setattr(panel.ygo_service, "_cards_cache", {"en": [card]})
        queue = ReviewQueueService(None)
        item = queue.enqueue_scan_result(dict(
            card_id=123, name=card.name, language="Unknown", edition="Unknown",
            review_reason="possible_copy", set_code=code,
            hybrid=dict(signals=["title"], codes=extra.pop("codes", [code] if code else []),
                        conflict=prior_conflict, **extra)))
        widget = panel.UncertaintyReviewPanel(queue, on_resolve=AsyncMock(), on_undo_resolutions=AsyncMock())
        widget.get_focused_item()
        with review_ui.column() as parent:
            widget._render_focused_inspector(item)
        return item, widget, parent

    return setup


@pytest.mark.parametrize("edition", ["Unlimited", "1st Edition"])
def test_observed_single_print_asks_only_edition_and_uses_validated_resolution(review, edition):
    item, widget, root = review([printing()])
    try:
        children = list(root.descendants())
        accept, = [e for e in children if e.props.get("label") == "Accept"]
        radios, = [e for e in children if e.tag == "q-option-group"]
        assert radios.value is None and not accept.enabled
        assert widget._scan_choice.language == "EN"
        assert not widget.manual_expanded and not widget._scan_choice.payload()
        assert widget.queue_service.batch_accept_above_threshold(0) == []
        assert any("Possible duplicate" in str(getattr(e, "text", "")) for e in children)
        radios.set_value(edition)
        assert accept.enabled
        result = asyncio.run(widget._accept_scan_choice(widget._scan_choice))
        assert (result.set_code, result.variant_id, result.image_id, result.rarity) == ("BOX1-EN041", "u1", 123, "Ultra Rare")
        assert result.language == "EN" and result.first_edition == (edition == "1st Edition")
        assert result.resolution_mode == "manual_override"
        widget.on_resolve.assert_awaited_once_with([result])
        assert asyncio.run(widget._accept_scan_choice(widget._scan_choice)) is None
        asyncio.run(widget.undo_last())
        widget.on_undo_resolutions.assert_awaited_once_with([result])
        assert item.status == "pending"
    finally:
        root.delete()


@pytest.mark.parametrize("code,conflict", [(None, False), ("BOX1-EN041", True)])
def test_single_guess_is_visible_and_needs_individual_accept(review, code, conflict):
    item, widget, root = review([printing()], code=code, prior_conflict=conflict)
    try:
        choice = widget._scan_choice
        assert choice.row["variant_id"] == "u1" and choice.language == "EN"
        assert choice.edition is None and not choice.observed
        assert not asyncio.run(widget._accept_scan_choice(choice))
        children = list(root.descendants())
        text = [getattr(e, "text", "") for e in children]
        assert all(value in text for value in ("Best guess", "Test Knight", "Example", "BOX1-EN041", "Ultra Rare"))
        assert any("Accept confirms" in (t or "") for t in text)
        assert any(e.props.get("src") == "/images/123.jpg"
                   and e.props.get("alt") == "Catalog image of Test Knight" for e in children)
        assert not widget.queue_service.batch_accept_above_threshold(0)
        widget.on_resolve.assert_not_awaited()
        choice.edition = "1st Edition"
        widget._sync_override_from_item(item)
        assert not asyncio.run(widget._accept_scan_choice(choice))
        assert item.status == "pending"
    finally:
        root.delete()


def test_explicit_art_rarity_and_language_and_catalog_invalidation(review):
    rows = [printing("BOX-001"), printing("BOX-001", variant="u2", art=987),
            printing("BOX-001", "New", "placeholder")]
    item, widget, root = review(rows, code="BOX-001")
    try:
        choice = widget._scan_choice
        assert len(choice.rows) == 2 and choice.row is None
        choice.choose(0)
        choice.edition = "1st Edition"
        assert choice.payload() is None
        choice.language = "FR"
        assert choice.payload()["variant_id"] == "u1"
        choice.choose(1)
        assert choice.language is None and choice.edition is None
        choice.language, choice.edition = "IT", "Unlimited"
        assert choice.payload()["image_id"] == 987
        rows.clear()
        assert asyncio.run(widget._accept_scan_choice(choice)) is None
        assert item.status == "pending"
        widget.on_resolve.assert_not_awaited()
    finally:
        root.delete()


def test_catalog_comparison_keeps_physical_language_and_drops_english_variant(review):
    code = "BOX1-SP041"
    local = dict(language="ES", physical_code=code, reference_code="BOX1-EN041")
    row = dict(set_code=code, image_id=123, variant_id=None, rarity="Rare")
    finish = dict(card_id=123, set_code=code, printings=[row], suggested=[])
    item, widget, root = review([printing()], code=code, localized=local, finish=finish)
    try:
        choice = widget._scan_choice
        assert choice.language == "ES"
        choice.edition = "Unlimited"
        result = asyncio.run(widget._accept_scan_choice(choice))
        assert result.item_id == item.id and result.variant_id is None
        assert (result.set_code, result.language, result.rarity) == (code, "ES", "Rare")
    finally:
        root.delete()


def test_placeholder_rarity_never_enables_accept_and_row_shows_only_code(review, review_ui):
    item, widget, root = review([printing(rarity="Unknown"), printing(rarity="New")])
    try:
        assert not widget._scan_choice.rows
        assert not any(e.props.get("label") == "Accept" for e in root.descendants())
        with root:
            with review_ui.column() as rail:
                widget._render_queue_row(item, is_focused=True)
        text = [getattr(e, "text", "") for e in rail.descendants()]
        assert item.set_code in text and not any("0%" in (t or "") for t in text)
    finally:
        root.delete()


def test_tied_finishes_share_one_preview_and_require_a_choice(review):
    item, widget, root = review([printing(), printing(rarity="Rare", variant="r1")])
    try:
        children = list(root.descendants())
        assert widget._scan_choice.row is None
        assert sum(e.props.get("src") == "/images/123.jpg" for e in children) == 1
        assert {"Rare", "Ultra Rare"} <= {e.props.get("label") for e in children}
        assert not next(e for e in children if e.props.get("label") == "Accept").enabled
        widget._scan_choice.choose(0)
        widget._scan_choice.edition = "Unlimited"
        assert widget._scan_choice.payload()["variant_id"] == "r1"
    finally:
        root.delete()


@pytest.mark.parametrize("pick", ["hit", "printing", "edit"])
def test_manual_hit_invalidates_suggested_accept(review, review_ui, pick):
    _, widget, root = review([printing()])
    try:
        previous = widget._scan_choice
        previous.edition = "1st Edition"
        with patch.object(panel.UncertaintyReviewPanel, "render_body"):
            if pick == "hit":
                widget._select_manual_hit(dict(name="New Knight", card_id=777, image_id=888,
                                               set_code="BOX-EN007", rarity="Common"))
            elif pick == "printing":
                widget.override_printings = [dict(set_code="BOX-EN007", rarity="Common", image_id=888)]
                widget._select_printing(0)
            else:
                widget._edit_print_field("override_set_code", "BOX-EN007")
        assert not asyncio.run(widget._accept_scan_choice(previous))
        with root:
            with review_ui.column() as updated:
                widget._render_focused_inspector(widget.get_focused_item())
        children = list(updated.descendants())
        if pick != "edit":
            assert any(e.props.get("src") == "/images/888.jpg" for e in children)
        assert not any(e.props.get("label") == "Accept" for e in children)
        widget.on_resolve.assert_not_awaited()
    finally:
        root.delete()


def test_long_printing_list_searches_visible_details(review):
    rows = [printing(code=f"BOX-EN00{i}", art=i + 1) for i in range(7)]
    _, _, root = review(rows, code=None)
    try:
        children = list(root.descendants())
        options = [e for e in children if "oy-print-option" in e.classes]
        assert len(options) == 7
        search = next(e for e in children if e.props.get("label") == "Filter printings")
        search.set_value("en002")
        assert [i for i, option in enumerate(options) if option.visible] == [2]
        search.set_value(None)
        assert all(option.visible for option in options)
    finally:
        root.delete()


def test_reference_and_info_follow_printing_changes(review, review_ui):
    item, widget, root = review([printing(), printing(code="ALT-EN001", variant="a1", art=456)], code=None)

    def info(tree):
        return next(e for e in tree.descendants() if e.props.get("label") == "Info")

    def reference(tree):
        pair = next(e for e in tree.descendants() if "oy-review-pair" in e.classes)
        panel = next(e for e in pair.descendants() if "oy-review-reference" in e.classes)
        return [e.props.get("src") for e in panel.descendants() if e.tag == "img"]

    def rebuild():
        with root:
            with review_ui.column() as updated:
                widget._render_focused_inspector(item)
        return updated

    try:
        assert not info(root).value
        info(root).set_value(True)
        choice = widget._scan_choice
        for index, row in enumerate(choice.rows):
            choice.choose(index)
            tree = rebuild()
            assert info(tree).value
            assert reference(tree) == [f"/images/{row['image_id']}.jpg"]
        assert len(choice.rows) == 2

        widget.override_printings = [dict(set_code="SET-EN001", rarity="Common", image_id=888)]
        with patch.object(panel.UncertaintyReviewPanel, "render_body"):
            widget._select_printing(0)
        tree = rebuild()
        assert info(tree).value and reference(tree) == ["/images/888.jpg"]
        info(tree).set_value(False)
        widget._edit_print_field("override_set_code", "OTHER-EN001")
        assert reference(tree) == []
        assert not info(rebuild()).value
    finally:
        root.delete()


def test_known_edition_survives_same_print_rarity_changes(review):
    item, widget, root = review([printing(), printing(rarity="Rare", variant="r2")])
    try:
        item.edition, item.first_edition = "1st Edition", True
        item.field_confidences["edition"] = .95
        widget._sync_override_from_item(item)
        assert widget.override_first_ed is True
        choice = panel._ScanChoice(item)
        choice.choose(0)
        assert choice.edition == "1st Edition"
        choice.edition = "Unlimited"
        choice.choose(1)
        assert choice.edition == "Unlimited"
        assert not choice.payload()["first_edition"]
    finally:
        root.delete()


@pytest.mark.parametrize("other,conflict,specific", [
    ("BOX1-ENO41", False, True),
    ("BOX1-ENO41", True, False),
    ("BOX1-EN042", False, False),
])
def test_numeric_alias_explains_only_a_zero_disagreement(review, other, conflict, specific):
    item, widget, root = review([printing()], codes=["BOX1-EN041", other],
                                 prior_conflict=conflict, numeric_code_review=True)
    try:
        labels = " ".join(str(getattr(e, "text", "")) for e in root.descendants())
        assert ("Check the set code BOX1-EN041" in labels) == specific
        assert ("Conflicting reads" in labels) != specific
        assert widget._scan_choice.conflict and not widget._scan_choice.observed
        assert item.status == "pending"
    finally:
        root.delete()
