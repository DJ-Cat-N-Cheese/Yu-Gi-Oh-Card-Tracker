"""
Comprehensive tests for Item #6 (#543):
Non-Blocking Uncertainty Review Queue, Batch Resolution, Atomic Persistence,
Scanner Non-Blocking Routing, and Reusable UI Keyboard/Wiring Guards.
"""

from __future__ import annotations

import ast
import json
import os
import threading

import pytest

from src.services.review_queue import REASON_AMBIGUOUS_ART, REASON_AMBIGUOUS_RARITY, REASON_LOW_CONFIDENCE, REASON_UNMATCHED_IMPORT, ReviewCandidate, ReviewQueueService, should_route_to_review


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


# ---------------------------------------------------------------------------
# 5. Keyboard Shortcut Input-Focus Guard, UI Panel Wiring & Lightweight CI Safety
# ---------------------------------------------------------------------------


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
