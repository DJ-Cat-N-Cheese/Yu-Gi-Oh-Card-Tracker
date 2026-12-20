"""
Comprehensive tests for Item #6 (#543):
Non-Blocking Uncertainty Review Queue, Batch Resolution, Atomic Persistence,
Scanner Non-Blocking Routing, and Reusable UI Keyboard/Wiring Guards.
"""

from __future__ import annotations

import ast
import asyncio
import json
import os
import threading
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.core.changelog_manager import ChangelogManager
from src.core.models import ApiCard, Collection
from src.services.review_queue import (
    REASON_AMBIGUOUS_ART,
    REASON_AMBIGUOUS_RARITY,
    REASON_AMBIGUOUS_VARIANT,
    REASON_LOW_CONFIDENCE,
    REASON_UNMATCHED_IMPORT,
    ReviewCandidate,
    ReviewQueueService,
    ReviewResolution,
    _normalize_confidence,
    _normalize_heuristic_score,
    has_unresolved_rarity_or_printing,
    should_route_to_review,
)
from src.services.scanner.session_state import CardReplacementStateMachine, SessionSlotTracker
from src.ui.components.uncertainty_review import (
    REVIEW_QUEUE_CSS_JS,
    UncertaintyReviewPanel,
    _thumbnail_data_uri,
    is_editable_target,
    resolve_keyboard_action,
)


def _sample_candidates(card_id=14558127, name="Ash Blossom & Joyous Spring", set_code="RA01-EN008"):
    return [
        ReviewCandidate(
            card_id=card_id,
            name=name,
            set_code=set_code,
            rarity="Super Rare",
            language="EN",
            edition="1st Edition",
            first_edition=True,
            image_id=card_id,
            variant_id=f"v_{set_code}_sr",
            confidence=0.91,
        ),
        ReviewCandidate(
            card_id=card_id,
            name=name,
            set_code=set_code,
            rarity="Ultra Rare",
            language="EN",
            edition="1st Edition",
            first_edition=True,
            image_id=card_id,
            variant_id=f"v_{set_code}_ur",
            confidence=0.88,
        ),
        ReviewCandidate(
            card_id=card_id,
            name=name,
            set_code=set_code,
            rarity="Secret Rare",
            language="EN",
            edition="1st Edition",
            first_edition=True,
            image_id=card_id,
            variant_id=f"v_{set_code}_scr",
            confidence=0.84,
        ),
    ]


# ---------------------------------------------------------------------------
# 1. Core Queue Operations: Enqueue, Resolve, Skip, Discard, Single Undo
# ---------------------------------------------------------------------------


def test_enqueue_resolve_skip_discard_and_undo_single(tmp_path):
    q = ReviewQueueService(storage_path=str(tmp_path / "review_queue.json"))

    item_scan = q.enqueue(
        source="scan",
        source_detail="hands_free",
        reason=REASON_LOW_CONFIDENCE,
        name="Dark Magician",
        card_id=46986414,
        set_code="LOB-EN005",
        overall_confidence=0.72,
        candidates=[
            ReviewCandidate(
                card_id=46986414,
                name="Dark Magician",
                set_code="LOB-EN005",
                rarity="Ultra Rare",
                confidence=0.72,
            )
        ],
    )
    item_import = q.enqueue(
        source="import",
        source_detail="cardmarket_csv",
        reason=REASON_UNMATCHED_IMPORT,
        name="Blue-Eyes White Dragon",
        set_code="SDK-E001",
        raw_metadata={"raw_line": "Blue-Eyes White Dragon;SDK-E001;UR;EN;NM;1"},
    )

    assert q.pending_count() == 2
    assert q.counts_by_source() == {"scan": 1, "import": 1}

    # Resolve scan item via candidate
    res = q.resolve_item(item_scan.id, candidate_index=0)
    assert res.card_id == 46986414
    assert res.rarity == "Ultra Rare"
    assert q.pending_count() == 1

    # Undo resolve with reverse callback
    reversed_deltas = []
    undone = q.undo_last(on_reverse_resolutions=lambda rs: reversed_deltas.extend(rs))
    assert undone is not None
    assert undone.action == "resolve"
    assert len(reversed_deltas) == 1
    assert reversed_deltas[0].item_id == item_scan.id
    assert q.pending_count() == 2
    assert q.get_item(item_scan.id).status == "pending"
    assert q.get_item(item_scan.id).resolution is None

    # Resolve import item via manual override
    ov_res = q.resolve_item(
        item_import.id,
        manual_override={
            "card_id": 89631139,
            "name": "Blue-Eyes White Dragon",
            "set_code": "SDK-001",
            "rarity": "Ultra Rare",
            "language": "EN",
            "first_edition": True,
        },
    )
    assert ov_res.card_id == 89631139
    assert ov_res.resolution_mode == "manual_override"
    assert ov_res.first_edition is True

    # Skip and undo
    q.skip_item(item_scan.id)
    assert q.get_item(item_scan.id).status == "skipped"
    assert q.pending_count() == 0
    q.undo_last()
    assert q.get_item(item_scan.id).status == "pending"

    # Discard and undo
    q.discard_item(item_scan.id)
    assert q.get_item(item_scan.id).status == "discarded"
    q.undo_last()
    assert q.get_item(item_scan.id).status == "pending"


def test_bounded_thumbnails_and_thread_safety(tmp_path):
    q = ReviewQueueService(
        storage_path=str(tmp_path / "rq.json"),
        auto_save=False,
        max_in_memory_thumbnails=16,
        max_thumbnail_bytes=4096,
    )

    # Enqueue 120 items concurrently across 4 threads (simulating burst scanning)
    def worker(tid: int):
        for i in range(30):
            q.enqueue(
                source="scan",
                reason=REASON_LOW_CONFIDENCE,
                name=f"Card {tid}-{i}",
                thumbnail_bytes=b"\xff\xd8" + b"x" * 200,
            )

    threads = [threading.Thread(target=worker, args=(t,)) for t in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert q.pending_count() == 120
    # In-memory thumbnail cache is strictly bounded
    assert q.in_memory_thumbnail_count() == 16

    # Oversized thumbnail bytes are never retained in RAM
    huge = q.enqueue(
        source="scan",
        reason=REASON_LOW_CONFIDENCE,
        name="Oversize Crop",
        thumbnail_bytes=b"0" * 10000,
    )
    assert huge.thumbnail_bytes is None
    assert q.in_memory_thumbnail_count() <= 16


# ---------------------------------------------------------------------------
# 2. Batch Grouping, Batch Resolution, Strict Ambiguous-Rarity Guard & Batch Undo
# ---------------------------------------------------------------------------


def test_group_similar_and_batch_resolve_with_undo(tmp_path):
    q = ReviewQueueService(storage_path=str(tmp_path / "rq.json"))

    # 12 copies of Ash Blossom from RA01 with ambiguous_rarity
    ash_ids = []
    for _ in range(12):
        it = q.enqueue(
            source="scan",
            reason=REASON_AMBIGUOUS_RARITY,
            card_id=14558127,
            name="Ash Blossom & Joyous Spring",
            set_code="RA01-EN008",
            rarity_candidates=["Super Rare", "Ultra Rare", "Secret Rare"],
            candidates=_sample_candidates(),
            overall_confidence=0.93,
        )
        ash_ids.append(it.id)

    # Plus 2 unrelated alt-art items
    for _ in range(2):
        q.enqueue(
            source="scan",
            reason=REASON_AMBIGUOUS_ART,
            card_id=46986414,
            name="Dark Magician",
            set_code="MP24-EN001",
            candidates=[
                ReviewCandidate(
                    card_id=46986414,
                    name="Dark Magician",
                    set_code="MP24-EN001",
                    rarity="Quarter Century Secret Rare",
                    image_id=46986414,
                    confidence=0.90,
                )
            ],
            overall_confidence=0.90,
        )

    groups = q.group_similar_items()
    assert len(groups) == 2
    assert groups[0].count == 12
    assert groups[0].card_id == 14558127
    assert groups[0].reason == REASON_AMBIGUOUS_RARITY
    assert set(groups[0].shared_rarities) == {"Secret Rare", "Super Rare", "Ultra Rare"}

    # Batch resolve all 12 copies as Secret Rare atomically
    resolutions = q.batch_resolve(groups[0].item_ids, override={"rarity": "Secret Rare"})
    assert len(resolutions) == 12
    assert all(r.rarity == "Secret Rare" and r.variant_id == "v_RA01-EN008_scr" for r in resolutions)
    assert q.pending_count() == 2

    # Single batch undo restores all 12 items and returns all 12 deltas
    rolled_back = []
    entry = q.undo_last(on_reverse_resolutions=lambda rs: rolled_back.extend(rs))
    assert entry is not None
    assert entry.action == "batch_resolve"
    assert len(rolled_back) == 12
    assert q.pending_count() == 14
    assert all(q.get_item(iid).status == "pending" for iid in ash_ids)


def test_strict_guard_never_silently_guesses_ambiguous_rarity(tmp_path):
    q = ReviewQueueService(storage_path=str(tmp_path / "rq.json"))

    ambig_rarity = q.enqueue(
        source="scan",
        reason=REASON_AMBIGUOUS_RARITY,
        card_id=14558127,
        name="Ash Blossom",
        set_code="RA01-EN008",
        rarity_candidates=["Super Rare", "Ultra Rare"],
        candidates=_sample_candidates(),
        overall_confidence=0.97,
    )
    high_conf_art = q.enqueue(
        source="scan",
        reason=REASON_AMBIGUOUS_ART,
        card_id=46986414,
        name="Dark Magician",
        set_code="LOB-EN005",
        candidates=[
            ReviewCandidate(
                card_id=46986414,
                name="Dark Magician",
                set_code="LOB-EN005",
                rarity="Ultra Rare",
                confidence=0.94,
            )
        ],
        overall_confidence=0.94,
    )

    # 1. resolve_item without explicit candidate or explicit rarity MUST raise
    with pytest.raises(ValueError, match="ambiguous_rarity"):
        q.resolve_item(ambig_rarity.id)

    # 2. batch_resolve without explicit rarity or candidate_index MUST raise (atomic, zero mutations)
    with pytest.raises(ValueError, match="ambiguous_rarity"):
        q.batch_resolve([ambig_rarity.id, high_conf_art.id])
    assert q.get_item(ambig_rarity.id).status == "pending"
    assert q.get_item(high_conf_art.id).status == "pending"

    # 3. batch_accept_above_threshold MUST strictly exclude ambiguous_rarity AND ambiguous_art
    unambiguous_low_conf = q.enqueue(
        source="scan",
        reason=REASON_LOW_CONFIDENCE,
        card_id=46986414,
        name="Dark Magician",
        set_code="SDY-006",
        candidates=[
            ReviewCandidate(
                card_id=46986414,
                name="Dark Magician",
                set_code="SDY-006",
                rarity="Ultra Rare",
                confidence=0.92,
            )
        ],
        overall_confidence=0.91,
    )
    accepted = q.batch_accept_above_threshold(0.85)
    assert len(accepted) == 1
    assert accepted[0].item_id == unambiguous_low_conf.id
    assert q.get_item(ambig_rarity.id).status == "pending"
    assert q.get_item(high_conf_art.id).status == "pending"

    # 4. Mixed-set rarity override guard
    other_set = q.enqueue(
        source="scan",
        reason=REASON_AMBIGUOUS_RARITY,
        card_id=14558127,
        name="Ash Blossom",
        set_code="DUDE-EN003",
        rarity_candidates=["Ultra Rare", "Secret Rare"],
        candidates=_sample_candidates(set_code="DUDE-EN003"),
    )
    with pytest.raises(ValueError, match="mixed sets"):
        q.batch_resolve([ambig_rarity.id, other_set.id], override={"rarity": "Ultra Rare"})


def test_batch_discard_and_single_undo(tmp_path):
    q = ReviewQueueService(storage_path=str(tmp_path / "rq.json"))
    ids = [q.enqueue(source="import", reason=REASON_UNMATCHED_IMPORT, name=f"Row {i}").id for i in range(4)]

    discarded = q.batch_discard(ids[:3])
    assert len(discarded) == 3
    assert q.pending_count() == 1

    entry = q.undo_last()
    assert entry is not None
    assert entry.action == "batch_discard"
    assert q.pending_count() == 4


# ---------------------------------------------------------------------------
# 3. Atomic Persistence, Reload Recovery & Safe commit_resolved
# ---------------------------------------------------------------------------


def test_atomic_persistence_reload_and_commit_preserves_pending(tmp_path):
    path = str(tmp_path / "review_queue.json")
    q1 = ReviewQueueService(storage_path=path)

    it1 = q1.enqueue(
        source="scan",
        reason=REASON_LOW_CONFIDENCE,
        name="Effect Veiler",
        card_id=97268402,
        set_code="RA01-EN002",
        candidates=[
            ReviewCandidate(card_id=97268402, name="Effect Veiler", set_code="RA01-EN002", rarity="Super Rare", confidence=0.80)
        ],
    )
    it2 = q1.enqueue(
        source="scan",
        reason=REASON_AMBIGUOUS_RARITY,
        name="Infinite Impermanence",
        card_id=10045474,
        set_code="RA01-EN075",
        rarity_candidates=["Super Rare", "Ultra Rare"],
        candidates=_sample_candidates(card_id=10045474, name="Infinite Impermanence", set_code="RA01-EN075"),
    )
    q1.resolve_item(it1.id, candidate_index=0)

    # Reload into a brand-new service instance
    q2 = ReviewQueueService(storage_path=path)
    assert q2.pending_count() == 1
    assert q2.get_item(it1.id).status == "resolved"
    assert q2.get_item(it2.id).status == "pending"
    assert q2.can_undo() is True

    # commit_resolved only commits explicitly resolved items and keeps pending untouched
    committed = q2.commit_resolved()
    assert len(committed) == 1
    assert committed[0].item_id == it1.id
    assert q2.pending_count() == 1
    assert q2.get_item(it2.id).status == "pending"

    # Calling commit_resolved again is idempotent
    assert q2.commit_resolved() == []


def test_corrupt_or_truncated_persistence_file_recovers_cleanly(tmp_path):
    path = tmp_path / "review_queue.json"
    path.write_text('{"version": 1, "items": [{"id": "abc", "name": "Truncated', encoding="utf-8")

    q = ReviewQueueService(storage_path=str(path))
    assert q.pending_count() == 0
    # Backup of corrupt file created so data isn't silently vanished
    backups = list(tmp_path.glob("review_queue.json.corrupt.*"))
    assert len(backups) == 1

    # Service remains fully operational and writes valid atomic JSON on next enqueue
    it = q.enqueue(source="scan", reason=REASON_LOW_CONFIDENCE, name="Recovered Card")
    assert q.pending_count() == 1
    loaded = json.loads(path.read_text(encoding="utf-8"))
    assert loaded["items"][0]["id"] == it.id


# ---------------------------------------------------------------------------
# 4. Non-Blocking Scanner Routing & ScanPage Integration
# ---------------------------------------------------------------------------


def test_should_route_to_review_classification():
    # High-confidence auto_accept -> direct accept
    ok_res = {
        "auto_accept": True,
        "ambiguity_flag": False,
        "rarity_auto_accept": True,
        "candidates": [{"card_id": 1, "name": "Card", "set_code": "LOB-EN001", "rarity": "Common"}],
    }
    assert should_route_to_review(ok_res) == (False, "", "")

    # No card detected -> neither review nor accept
    assert should_route_to_review({"no_card_detected": True}) == (False, "", "")

    # Ambiguous rarity
    rar_res = {
        "auto_accept": False,
        "ambiguity_flag": True,
        "review_reason": "ambiguous_rarity",
        "rarity_candidates": ["Super Rare", "Ultra Rare"],
        "rarity_auto_accept": False,
        "candidates": [{"card_id": 1, "name": "Ash", "set_code": "RA01-EN008", "rarity": "Super Rare"}],
    }
    needs, reason, _ = should_route_to_review(rar_res)
    assert needs is True
    assert reason == REASON_AMBIGUOUS_RARITY

    # Ambiguous art
    art_res = {
        "auto_accept": False,
        "ambiguity_flag": True,
        "review_reason": "ambiguous_art",
        "alt_art_candidates": [{"image_id": 1}, {"image_id": 2}],
        "candidates": [{"card_id": 1, "name": "Dark Magician", "set_code": "MP24-EN001", "rarity": "QCR"}],
    }
    needs, reason, _ = should_route_to_review(art_res)
    assert needs is True
    assert reason == REASON_AMBIGUOUS_ART

    # Empty candidates -> low_confidence (routed for manual override)
    needs, reason, _ = should_route_to_review({"auto_accept": False, "candidates": []})
    assert needs is True
    assert reason == REASON_LOW_CONFIDENCE


def test_scan_page_non_blocking_routing_and_review_commit_undo(tmp_path):
    from src.ui.scan import ScanPage

    async def _fake_io_bound(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    page = ScanPage.__new__(ScanPage)
    page.recent_collection = Collection(name="Recent Scans")
    page.temp_scans_path = str(tmp_path / "scans_temp.json")
    page.review_queue = ReviewQueueService(storage_path=str(tmp_path / "review_queue.json"))
    page.pending_review_count = 0
    page.review_panel = None
    page.tabs = None
    page.slot_tracker = SessionSlotTracker(enabled=True, page=1, slot=1, slots_per_page=9)
    page.state_machine = CardReplacementStateMachine()
    page.hands_free_enabled = True
    page.hud_state = "Waiting"
    page.last_ack_message = ""
    page.default_condition = "Near Mint"
    page.default_first_ed = False
    page.default_storage = "Trade Binder"
    page.default_language = "EN"
    page.save_warped_scan = False
    page.save_raw_scan = False
    page.load_data = AsyncMock()
    page._ensure_global_variant_exists = AsyncMock()
    page.render_session_stats = MagicMock()
    page.render_review_cta = MagicMock()
    page.render_hands_free_hud_bar = MagicMock()

    api_card = ApiCard(id=14558127, name="Ash Blossom", type="Effect Monster", frameType="effect", desc="")

    with patch("src.ui.scan.run.io_bound", side_effect=_fake_io_bound), \
         patch("src.ui.scan.persistence.save_ui_state"), \
         patch("src.ui.scan.ygo_service.get_card", return_value=api_card), \
         patch("src.ui.scan.changelog_manager.log_change"), \
         patch("src.ui.scan.ui.notify"):

        # 1. Uncertain scan routes non-blockingly to ReviewQueueService (zero dialogs!)
        uncertain_res = {
            "card_id": 14558127,
            "name": "Ash Blossom",
            "set_code": "RA01-EN008",
            "rarity": "Super Rare",
            "rarity_candidates": ["Super Rare", "Ultra Rare"],
            "rarity_auto_accept": False,
            "auto_accept": False,
            "ambiguity_flag": True,
            "review_reason": "ambiguous_rarity",
            "overall_confidence": 0.91,
            "candidates": [
                {"card_id": 14558127, "name": "Ash Blossom", "set_code": "RA01-EN008", "rarity": "Super Rare", "score": 91},
                {"card_id": 14558127, "name": "Ash Blossom", "set_code": "RA01-EN008", "rarity": "Ultra Rare", "score": 89},
            ],
        }
        outcome = asyncio.run(page.handle_scan_result(uncertain_res))
        assert outcome == "queued_review"
        assert page.pending_review_count == 1
        assert page.get_session_card_count() == 0

        # 2. High-confidence scan auto-accepts immediately without interruption
        confident_res = {
            "card_id": 14558127,
            "name": "Ash Blossom",
            "set_code": "DUDE-EN003",
            "rarity": "Ultra Rare",
            "auto_accept": True,
            "ambiguity_flag": False,
            "rarity_auto_accept": True,
            "candidates": [
                {"card_id": 14558127, "name": "Ash Blossom", "set_code": "DUDE-EN003", "rarity": "Ultra Rare", "score": 98}
            ],
        }
        outcome2 = asyncio.run(page.handle_scan_result(confident_res))
        assert outcome2 == "auto_accepted"
        assert page.get_session_card_count() == 1
        assert page.pending_review_count == 1

        # 3. Resolve queued item -> commits into recent_collection
        queued_item = page.review_queue.list_items(status="pending")[0]
        resolution = page.review_queue.resolve_item(queued_item.id, candidate_index=1)
        asyncio.run(page.on_review_resolved([resolution]))
        assert page.get_session_card_count() == 2
        assert page.pending_review_count == 0

        # 4. Undo review resolution -> removes card from recent_collection & restores pending
        undone = page.review_queue.undo_last()
        asyncio.run(page.on_review_undo_resolutions(undone.added_resolutions))
        assert page.get_session_card_count() == 1
        assert page.pending_review_count == 1

        # 5. clear_session preserves pending review items
        asyncio.run(page.clear_session())
        assert page.get_session_card_count() == 0
        assert page.pending_review_count == 1


def test_scan_py_has_zero_blocking_ambiguity_dialog_references():
    scan_path = os.path.join(os.path.dirname(__file__), "..", "src", "ui", "scan.py")
    src = open(scan_path, "r", encoding="utf-8").read()
    assert "AmbiguityDialog" not in src
    assert "UncertaintyReviewPanel" in src
    assert "ReviewQueueService" in src


# ---------------------------------------------------------------------------
# 5. Keyboard Shortcut Input-Focus Guard, UI Panel Wiring & Lightweight CI Safety
# ---------------------------------------------------------------------------


def test_keyboard_input_focus_guard_and_shortcuts():
    # Editable targets MUST always be blocked
    for tag in ("input", "INPUT", "textarea", "select", "option"):
        assert is_editable_target(tag) is True
        for key in ("1", "Enter", "s", "Delete", "z", "j", "k", "ArrowDown", "ArrowUp"):
            assert resolve_keyboard_action(key, target_tag=tag) is None

    assert is_editable_target("div", is_contenteditable=True) is True
    assert resolve_keyboard_action("1", target_tag="div", is_contenteditable=True) is None
    assert resolve_keyboard_action("z", target_tag="body", ctrl_key=True) is None
    assert resolve_keyboard_action("z", target_tag="body", meta_key=True) is None

    # Non-editable target shortcuts
    assert resolve_keyboard_action("1", target_tag="body") == ("pick_candidate", 0)
    assert resolve_keyboard_action("5", target_tag="div") == ("pick_candidate", 4)
    assert resolve_keyboard_action("s", target_tag="body") == ("skip", None)
    assert resolve_keyboard_action("Delete", target_tag="body") == ("discard", None)
    assert resolve_keyboard_action("z", target_tag="body") == ("undo", None)
    assert resolve_keyboard_action("j", target_tag="body") == ("nav_next", 1)
    assert resolve_keyboard_action("ArrowDown", target_tag="body") == ("nav_next", 1)
    assert resolve_keyboard_action("k", target_tag="body") == ("nav_prev", -1)
    assert resolve_keyboard_action("ArrowUp", target_tag="body") == ("nav_prev", -1)

    # Enter disabled on ambiguous_rarity, enabled on low_confidence
    ambig_item = ReviewQueueService(storage_path=None).enqueue(
        reason=REASON_AMBIGUOUS_RARITY,
        name="Ash Blossom",
        candidates=_sample_candidates(),
    )
    low_conf_item = ReviewQueueService(storage_path=None).enqueue(
        reason=REASON_LOW_CONFIDENCE,
        name="Dark Magician",
        candidates=_sample_candidates(),
    )
    assert resolve_keyboard_action("Enter", target_tag="body", focused_item=ambig_item) is None
    assert resolve_keyboard_action("Enter", target_tag="body", focused_item=low_conf_item) == ("accept_top", 0)


def test_uncertainty_review_panel_keyboard_and_wiring(tmp_path):
    q = ReviewQueueService(storage_path=str(tmp_path / "rq.json"))
    it1 = q.enqueue(
        source="scan",
        reason=REASON_AMBIGUOUS_RARITY,
        card_id=14558127,
        name="Ash Blossom",
        set_code="RA01-EN008",
        candidates=_sample_candidates(),
    )
    it2 = q.enqueue(
        source="import",
        reason=REASON_LOW_CONFIDENCE,
        card_id=46986414,
        name="Dark Magician",
        set_code="LOB-EN005",
        candidates=[
            ReviewCandidate(card_id=46986414, name="Dark Magician", set_code="LOB-EN005", rarity="Ultra Rare", confidence=0.82)
        ],
    )

    resolved_cb = []
    undone_cb = []
    panel = UncertaintyReviewPanel(
        q,
        on_resolve=lambda rs: resolved_cb.extend(rs),
        on_undo_resolutions=lambda rs: undone_cb.extend(rs),
        panel_id="test-panel",
    )

    with patch("src.ui.components.uncertainty_review.ui.notify"):
        # Ignored when focused inside input or contenteditable
        assert asyncio.run(panel.handle_keydown_event({"panel_id": "test-panel", "key": "1", "target_tag": "input"})) is False
        assert asyncio.run(panel.handle_keydown_event({"panel_id": "test-panel", "key": "s", "target_tag": "div", "is_contenteditable": True})) is False

        # Enter blocked on ambiguous_rarity item
        assert panel.get_focused_item().id == it1.id
        assert asyncio.run(panel.handle_keydown_event({"panel_id": "test-panel", "key": "Enter", "target_tag": "body"})) is False
        assert q.pending_count() == 2

        # Press '2' picks candidate index 1 (Ultra Rare) explicitly
        assert asyncio.run(panel.handle_keydown_event({"panel_id": "test-panel", "key": "2", "target_tag": "body"})) is True
        assert len(resolved_cb) == 1
        assert resolved_cb[0].rarity == "Ultra Rare"
        assert q.pending_count() == 1

        # Press 'z' undoes last resolution and triggers on_undo_resolutions
        assert asyncio.run(panel.handle_keydown_event({"panel_id": "test-panel", "key": "z", "target_tag": "body"})) is True
        assert len(undone_cb) == 1
        assert q.pending_count() == 2

        # Navigate down with 'j' to it2, then Enter accepts top candidate on low_confidence
        assert asyncio.run(panel.handle_keydown_event({"panel_id": "test-panel", "key": "j", "target_tag": "body"})) is True
        assert panel.focused_item_id == it2.id
        assert asyncio.run(panel.handle_keydown_event({"panel_id": "test-panel", "key": "Enter", "target_tag": "body"})) is True
        assert q.pending_count() == 1

    # Verify CSS/JS includes >=44px touch target, focus-visible outline, and input-focus guard
    assert "min-height: 44px" in REVIEW_QUEUE_CSS_JS
    assert ":focus-visible" in REVIEW_QUEUE_CSS_JS
    assert "input, textarea, select" in REVIEW_QUEUE_CSS_JS
    assert "isContentEditable" in REVIEW_QUEUE_CSS_JS


def test_review_queue_service_has_no_heavy_or_ui_imports():
    path = os.path.join(os.path.dirname(__file__), "..", "src", "services", "review_queue.py")
    tree = ast.parse(open(path, "r", encoding="utf-8").read())
    forbidden = {"nicegui", "cv2", "torch", "ultralytics", "easyocr", "doctr", "scipy", "langdetect"}
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert imported.isdisjoint(forbidden), f"Forbidden heavy/UI imports found: {imported & forbidden}"


# ---------------------------------------------------------------------------
# 6. Round 2 Regression Tests (R1-01 through R1-04)
# ---------------------------------------------------------------------------


def test_r1_01_scan_page_resolve_undo_symmetry_and_no_stale_changelog(tmp_path):
    """
    R1-01: Resolving a review item with explicit first_edition=False and storage_location=None
    while ScanPage defaults are default_first_ed=True and default_storage='Binder A' MUST:
    - add with exact resolution fields,
    - leave zero stale 'scan_temp' changelog entries,
    - cleanly remove back to total_cards == 0 on review undo,
    - not double-remove or double-rewind on a subsequent undo_recent_scan().
    """
    from src.ui.scan import ScanPage

    async def _fake_io_bound(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    page = ScanPage.__new__(ScanPage)
    page.recent_collection = Collection(name="Recent Scans")
    page.temp_scans_path = str(tmp_path / "scans_temp.json")
    page.review_queue = ReviewQueueService(storage_path=str(tmp_path / "review_queue.json"))
    page.pending_review_count = 0
    page.review_panel = None
    page.tabs = None
    page.slot_tracker = SessionSlotTracker(enabled=True, page=1, slot=1, slots_per_page=9)
    page.state_machine = CardReplacementStateMachine()
    page.default_condition = "Near Mint"
    page.default_first_ed = True
    page.default_storage = "Binder A"
    page.default_language = "EN"
    page.save_warped_scan = False
    page.save_raw_scan = False
    page.load_data = AsyncMock()
    page._ensure_global_variant_exists = AsyncMock()
    page.render_session_stats = MagicMock()
    page.render_review_cta = MagicMock()
    page.render_hands_free_hud_bar = MagicMock()

    isolated_changelog = ChangelogManager(data_dir=str(tmp_path / "changelogs"))
    api_card = ApiCard(id=14558127, name="Ash Blossom", type="Effect Monster", frameType="effect", desc="")

    item = page.review_queue.enqueue(
        source="scan",
        reason=REASON_LOW_CONFIDENCE,
        card_id=14558127,
        name="Ash Blossom",
        set_code="RA01-EN008",
        first_edition=False,
        storage_location=None,
        candidates=[
            ReviewCandidate(
                card_id=14558127,
                name="Ash Blossom",
                set_code="RA01-EN008",
                rarity="Ultra Rare",
                first_edition=False,
                storage_location=None,
                confidence=0.80,
            )
        ],
    )
    resolution = page.review_queue.resolve_item(item.id, candidate_index=0)
    assert resolution.first_edition is False
    assert resolution.storage_location is None

    with patch("src.ui.scan.run.io_bound", side_effect=_fake_io_bound), \
         patch("src.ui.scan.persistence.save_ui_state"), \
         patch("src.ui.scan.ygo_service.get_card", return_value=api_card), \
         patch("src.ui.scan.changelog_manager", isolated_changelog), \
         patch("src.ui.scan.ui.notify"):

        asyncio.run(page.on_review_resolved([resolution]))
        assert page.get_session_card_count() == 1
        assert page.slot_tracker.slot == 2
        entry = page.recent_collection.cards[0].variants[0].entries[0]
        assert entry.first_edition is False
        assert entry.storage_location is None
        # No stale scan_temp changelog entry from review resolution
        assert isolated_changelog.load_history("scan_temp") == []

        # Undo via Review Queue -> cleanly removes back to 0 and rewinds slot
        undone = page.review_queue.undo_last()
        assert undone is not None
        asyncio.run(page.on_review_undo_resolutions(undone.added_resolutions))
        assert page.get_session_card_count() == 0
        assert page.slot_tracker.slot == 1
        assert isolated_changelog.load_history("scan_temp") == []

        # Subsequent Scan HUD undo must be a safe no-op (no double-undo)
        asyncio.run(page.undo_recent_scan())
        assert page.get_session_card_count() == 0
        assert page.slot_tracker.slot == 1


def test_r1_02_monotonic_confidence_and_strict_batch_accept_guards(tmp_path):
    """
    R1-02: _normalize_confidence and _normalize_heuristic_score are monotonic, and
    batch_accept_above_threshold + Enter shortcut NEVER silently accept ambiguous_art,
    ambiguous_rarity, ambiguous_variant, multi-rarity_candidates, or rarity='Unknown'.
    """
    # Monotonicity checks
    assert _normalize_confidence(0.0) <= _normalize_confidence(0.5) <= _normalize_confidence(1.0)
    assert _normalize_confidence(90) <= _normalize_confidence(100) <= _normalize_confidence(130)
    assert _normalize_heuristic_score(90) < _normalize_heuristic_score(100) < _normalize_heuristic_score(130) < _normalize_heuristic_score(170)
    assert _normalize_heuristic_score(90) < 0.60

    q = ReviewQueueService(storage_path=str(tmp_path / "rq.json"))

    # 1. ambiguous_art with overall_confidence=0.60 and heuristic score=90
    it_art = q.enqueue_scan_result({
        "card_id": 46986414,
        "name": "Dark Magician",
        "set_code": "MP24-EN001",
        "rarity": "Quarter Century Secret Rare",
        "review_reason": "ambiguous_art",
        "overall_confidence": 0.60,
        "candidates": [
            {"card_id": 46986414, "name": "Dark Magician", "set_code": "MP24-EN001", "rarity": "Quarter Century Secret Rare", "score": 90}
        ],
    })
    assert it_art.candidates[0].confidence < 0.60

    # 2. ambiguous_rarity
    it_rar = q.enqueue(
        source="scan",
        reason=REASON_AMBIGUOUS_RARITY,
        card_id=14558127,
        name="Ash Blossom",
        set_code="RA01-EN008",
        rarity_candidates=["Super Rare", "Ultra Rare"],
        candidates=_sample_candidates(),
        overall_confidence=0.96,
    )

    # 3. ambiguous_variant
    it_var = q.enqueue(
        source="scan",
        reason=REASON_AMBIGUOUS_VARIANT,
        card_id=89631139,
        name="Blue-Eyes White Dragon",
        set_code="LOB-EN001",
        candidates=[
            ReviewCandidate(card_id=89631139, name="Blue-Eyes White Dragon", set_code="LOB-EN001", rarity="Ultra Rare", confidence=0.95)
        ],
        overall_confidence=0.95,
    )

    # 4. import item with non-concrete rarity="Unknown"
    it_unk = q.enqueue(
        source="import",
        reason=REASON_UNMATCHED_IMPORT,
        card_id=89631139,
        name="Blue-Eyes White Dragon",
        set_code="SDK-001",
        candidates=[
            ReviewCandidate(card_id=89631139, name="Blue-Eyes White Dragon", set_code="SDK-001", rarity="Unknown", confidence=0.96)
        ],
        overall_confidence=0.96,
    )

    # 5. low_confidence item that still carries multiple distinct rarity_candidates
    it_multi_rar = q.enqueue(
        source="scan",
        reason=REASON_LOW_CONFIDENCE,
        card_id=14558127,
        name="Ash Blossom",
        set_code="RA01-EN008",
        rarity_candidates=["Super Rare", "Secret Rare"],
        candidates=_sample_candidates(),
        overall_confidence=0.93,
    )

    # 6. Eligible unambiguous high-confidence item with concrete rarity
    it_ok = q.enqueue(
        source="scan",
        reason=REASON_LOW_CONFIDENCE,
        card_id=97268402,
        name="Effect Veiler",
        set_code="DREV-EN002",
        candidates=[
            ReviewCandidate(card_id=97268402, name="Effect Veiler", set_code="DREV-EN002", rarity="Ultra Rare", confidence=0.91)
        ],
        overall_confidence=0.89,
    )

    for blocked in (it_art, it_rar, it_var, it_unk, it_multi_rar):
        assert has_unresolved_rarity_or_printing(blocked) is True
        assert resolve_keyboard_action("Enter", target_tag="body", focused_item=blocked) is None

    assert has_unresolved_rarity_or_printing(it_ok) is False
    assert resolve_keyboard_action("Enter", target_tag="body", focused_item=it_ok) == ("accept_top", 0)

    accepted = q.batch_accept_above_threshold(0.85)
    assert [r.item_id for r in accepted] == [it_ok.id]
    for blocked in (it_art, it_rar, it_var, it_unk, it_multi_rar):
        assert q.get_item(blocked.id).status == "pending"


def test_r1_03_panel_offloads_mutations_and_thumbnail_reads_via_io_bound(tmp_path):
    """
    R1-03: UncertaintyReviewPanel async mutations and local thumbnail reads MUST run
    via run.io_bound rather than blocking the NiceGUI event loop.
    """
    q = ReviewQueueService(storage_path=str(tmp_path / "rq.json"))
    thumb_file = tmp_path / "crop.jpg"
    from PIL import Image
    Image.new("RGB", (20, 20), "red").save(thumb_file)

    it = q.enqueue(
        source="scan",
        reason=REASON_LOW_CONFIDENCE,
        card_id=97268402,
        name="Effect Veiler",
        set_code="DREV-EN002",
        thumbnail_bytes=thumb_file.read_bytes(),
        candidates=[
            ReviewCandidate(card_id=97268402, name="Effect Veiler", set_code="DREV-EN002", rarity="Ultra Rare", confidence=0.90)
        ],
        overall_confidence=0.90,
    )
    panel = UncertaintyReviewPanel(q, panel_id="io-test")

    # Synchronous _thumbnail_data_uri must NOT read from disk before async preload
    assert _thumbnail_data_uri(it, cache=panel._thumb_uri_cache) is None

    io_calls = []

    async def _tracking_io_bound(fn, *args, **kwargs):
        io_calls.append(getattr(fn, "__name__", repr(fn)))
        return fn(*args, **kwargs)

    with patch("src.ui.components.uncertainty_review.run.io_bound", side_effect=_tracking_io_bound), \
         patch("src.ui.components.uncertainty_review.ui.notify"):
        asyncio.run(panel._load_thumbnail_async(it.id, str(thumb_file)))
        assert _thumbnail_data_uri(it, cache=panel._thumb_uri_cache).startswith("data:image/jpeg;base64,")

        asyncio.run(panel.accept_candidate(it.id, 0))
        asyncio.run(panel.undo_last())
        assert panel.get_focused_item() is not None
        asyncio.run(panel.skip_focused())
        asyncio.run(panel.undo_last())
        assert panel.get_focused_item() is not None
        asyncio.run(panel.discard_focused())
        asyncio.run(panel.undo_last())
        asyncio.run(panel.batch_accept_high_confidence(0.85))
        asyncio.run(panel.undo_last())

    # Every disk read / mutation went through run.io_bound
    assert len(io_calls) >= 9


def test_r1_04_multi_panel_js_scoping_and_queue_pagination(tmp_path):
    """
    R1-04: Keyboard listener iterates all mounted panels via querySelectorAll to find
    the visible panel, and left-rail queue rendering paginates 500+ items cleanly.
    """
    assert "document.querySelectorAll('[data-oy-review-panel=\"true\"]')" in REVIEW_QUEUE_CSS_JS
    assert "p.offsetParent !== null" in REVIEW_QUEUE_CSS_JS
    assert "document.querySelector('[data-oy-review-panel=\"true\"]')" not in REVIEW_QUEUE_CSS_JS

    q = ReviewQueueService(storage_path=str(tmp_path / "rq.json"), auto_save=False)
    for i in range(520):
        q.enqueue(
            source="scan",
            reason=REASON_LOW_CONFIDENCE,
            name=f"Queued Card {i}",
        )

    panel = UncertaintyReviewPanel(q, panel_id="page-test")
    visible = panel.get_visible_items()
    assert len(visible) == 520

    page1, cur_page, total_pages = panel.get_page_slice(visible)
    assert cur_page == 1
    assert total_pages == 11
    assert len(page1) == 50

    panel.current_page = 11
    page11, cur_page, total_pages = panel.get_page_slice(visible)
    assert cur_page == 11
    assert len(page11) == 20

    # Focusing across page boundary updates current_page automatically
    panel.focused_item_id = visible[49].id
    panel.current_page = 1
    moved = panel.move_focus(1)
    assert moved is not None and moved.id == visible[50].id
    assert panel.current_page == 2


def test_manual_override_picker_stays_open_across_search_and_pick(tmp_path):
    """#625: a manual search or pick rebuilds the panel body; the picker must not collapse."""
    from unittest.mock import MagicMock

    q = ReviewQueueService(storage_path=str(tmp_path / "rq.json"))
    item = q.enqueue(source="scan", reason=REASON_LOW_CONFIDENCE, card_id=14558127,
                     name="Ash Blossom & Joyous Spring", set_code="RA01-EN008",
                     candidates=_sample_candidates(), overall_confidence=0.5)
    hit = {"card_id": 14558127, "name": "Ash Blossom & Joyous Spring", "set_code": "MP23-EN234",
           "rarity": "Prismatic Secret Rare", "image_id": 14558127, "variant_id": "v1"}
    panel = UncertaintyReviewPanel(q, panel_id="override-test", card_search_fn=lambda query: [hit])

    def built_expansion():
        fake_ui = MagicMock()
        with patch("src.ui.components.uncertainty_review.ui", fake_ui):
            panel._render_focused_inspector(item)
        calls = [c for c in fake_ui.expansion.call_args_list if c.args and "Override" in c.args[0]]
        assert len(calls) == 1
        return calls[0].kwargs

    first = built_expansion()
    assert first["value"] is False  # closed until the user opens it
    first["on_value_change"](MagicMock(value=True))  # the user opens it
    assert built_expansion()["value"] is True  # a plain refresh keeps it open

    async def _io_bound(fn, *args):
        return fn(*args)

    panel.manual_query = "ash"
    with patch.object(UncertaintyReviewPanel, "render_body"), \
         patch("src.ui.components.uncertainty_review.run.io_bound", side_effect=_io_bound):
        asyncio.run(panel._run_manual_search())
        assert panel.manual_results == [hit] and built_expansion()["value"] is True
        panel._select_manual_hit(hit)
    assert panel.override_set_code == "MP23-EN234" and built_expansion()["value"] is True
    assert panel.manual_query == "ash"  # the search text survives the rebuild

    built_expansion()["on_value_change"](MagicMock(value=False))  # closing it is remembered too
    assert built_expansion()["value"] is False


def test_override_search_lists_every_printing_and_the_printing_dropdown_fills_the_fields(tmp_path):
    """#629: one search hit per printing; choosing a printing fills set code, rarity and image."""
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from src.ui.components import uncertainty_review as ur

    sets = [SimpleNamespace(set_name="Legend of Blue Eyes", set_code="LOB-EN052", set_rarity="Super Rare",
                            image_id=None, variant_id="v-lob"),
            SimpleNamespace(set_name="Starter Deck", set_code="SDY-EN037", set_rarity="Common",
                            image_id=None, variant_id="v-sdy")]
    card = SimpleNamespace(id=53129443, name="Dark Hole", card_sets=sets, card_images=[SimpleNamespace(id=53129443)])
    other = SimpleNamespace(id=1, name="Pot of Greed", card_sets=sets[:1], card_images=[])
    with patch.object(ur.ygo_service, "get_card_index", lambda lang: {card.id: card, other.id: other}):
        hits = ur._default_card_search("dark hole")
        assert [(h["set_code"], h["rarity"], h["set_name"]) for h in hits] == [
            ("LOB-EN052", "Super Rare", "Legend of Blue Eyes"), ("SDY-EN037", "Common", "Starter Deck")]
        assert [h["set_code"] for h in ur._default_card_search("sdy-en")] == ["SDY-EN037"]  # by set code
        assert len(ur.card_printings(53129443)) == 2

        q = ReviewQueueService(storage_path=str(tmp_path / "rq.json"))
        item = q.enqueue(source="scan", reason=REASON_LOW_CONFIDENCE, card_id=53129443, name="Dark Hole",
                         set_code="LOB-EN052", candidates=_sample_candidates(53129443, "Dark Hole", "LOB-EN052"),
                         overall_confidence=0.5)
        panel = UncertaintyReviewPanel(q, panel_id="printing-test")
        panel.get_focused_item()
        assert len(panel.override_printings) == 2  # the item's card printings are offered right away

    with patch.object(UncertaintyReviewPanel, "render_body"):
        panel._select_manual_hit(hits[0])
        panel._select_printing(1)
    assert (panel.override_set_code, panel.override_rarity, panel.override_variant_id,
            panel.override_image_id) == ("SDY-EN037", "Common", "v-sdy", 53129443)

    fake_ui = MagicMock()
    with patch("src.ui.components.uncertainty_review.ui", fake_ui):
        panel._render_focused_inspector(item)
    select = [c for c in fake_ui.select.call_args_list if c.kwargs.get("label") == "Printing"]
    assert select and select[0].kwargs["value"] == 1 and "Starter Deck" in select[0].args[0][1]


def test_override_search_caps_by_card_so_many_printings_never_hide_another_card():
    """#629 R: a card with 60 printings must not push a second matching card off the list."""
    from types import SimpleNamespace

    from src.ui.components import uncertainty_review as ur

    many = [SimpleNamespace(set_name=f"S{i}", set_code=f"S{i:02d}-EN001", set_rarity="Common", image_id=None,
                            variant_id=f"v{i}") for i in range(60)]
    big = SimpleNamespace(id=1, name="Dark Hole", card_sets=many, card_images=[])
    dragon = SimpleNamespace(id=2, name="Dark Hole Dragon", card_sets=many[:1], card_images=[])
    other = SimpleNamespace(id=3, name="The Dark Hole Thing", card_sets=many[:1], card_images=[])
    index = {3: other, 1: big, 2: dragon}
    with patch.object(ur.ygo_service, "get_card_index", lambda lang: index):
        hits = ur._default_card_search("dark hole")
        assert len([h for h in hits if h["card_id"] == 1]) == 60  # every printing of the big card
        assert [h["card_id"] for h in hits if h["card_id"] != 1] == [2, 3]  # still listed, prefix first
        assert hits[0]["card_id"] == 1  # exact name first
        assert {h["card_id"] for h in ur._default_card_search("dark hole", limit=2)} == {1, 2}
