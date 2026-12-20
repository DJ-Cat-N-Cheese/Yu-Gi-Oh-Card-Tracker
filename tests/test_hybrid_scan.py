"""Hybrid scanner uses synthetic camera frames and a small, entirely local catalog."""
import asyncio
import json
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pytest

from src.services.review_queue import ReviewQueueService
from src.services.scanner import hybrid, local_readers, manager
from src.services.scanner.models import OCRResult, ScanDebugReport


def card(cid, name, code):
    printing = NS(set_code=code, set_rarity="Ultra Rare", image_id=cid, variant_id=str(cid))
    return NS(id=cid, name=name, card_sets=[printing], desc="This monster destroys another card.")


CARDS = {"en": [card(123, "Master of Chaos", "SET-EN001"), card(234, "Chaos Sorcerer", "SET-EN002")]}
MASTER = [["Master of Chaos", "00000123"], ["SET-EN001"]]


def classic():
    return dict(match_result=dict(auto_accept=True, identity_confident=True, rarity_auto_accept=True,
                                  language="EN", language_confidence=1, edition="Unlimited",
                                  candidates=[dict(card_id=123, name="Master of Chaos", image_id=123,
                                                   variant_id="123", rarity="Ultra Rare", set_code="SET-EN001")]),
                edition_analysis=dict(accepted=True, edition="Unlimited", first_edition=False, confidence=.99),
                best_ocr=OCRResult(engine="doctr", raw_text="", set_id="SET-EN001", card_passcode="00000123"))


def test_conflicting_second_frame_never_changes_catalog():
    catalog = hybrid.Catalog(CARDS)
    hit = hybrid.Evidence(catalog, MASTER)
    hit.add_frame([["Chaos Sorcerer"], ["SET-DE001"]])
    assert not hit.corroborated()
    assert hybrid.Evidence(catalog, MASTER).exact_ids() == {123}
    report = classic()
    hit.fuse(report)
    assert report["match_result"]["hybrid"]["conflict"]
    assert report["match_result"]["suggestion"]["set_code"] is None


def test_exact_title_beats_weaker_rival():
    hit = hybrid.Evidence(hybrid.Catalog(CARDS), [["Chaos Sorcererr"], []])
    report = dict(match_result={"title_review": {"name": "Master of Chaos", "card_id": 123}})
    hit.fuse(report)
    assert report["match_result"]["suggestion"]["card_id"] == 123
    assert report["match_result"]["hybrid"]["conflict"]


def test_exact_catalog_still_works_without_rapidfuzz(monkeypatch):
    monkeypatch.setattr(hybrid, "process", None)
    hit = hybrid.Evidence(hybrid.Catalog(CARDS), [["Maaster of Chaos", "00000123"], ["SET-EN001"]])
    assert hit.corroborated() and hit.ranked() == [123]
    assert hybrid.Evidence(hit.catalog, [["Maaster of Chaos"], []]).ranked() == [123]


@pytest.mark.parametrize("key,value", [
    ("set_id", "SET-DE001"), ("set_id", "SET-EN002"), ("set_id", None),
    ("card_passcode", "00000234"), ("conflicting_reads", True),
])
def test_raw_ocr_disagreement_blocks_auto(key, value):
    report = classic()
    setattr(report["best_ocr"], key, value)
    hybrid.Evidence(hybrid.Catalog(CARDS), MASTER).fuse(report)
    assert not report["match_result"]["auto_accept"]


def test_only_corroborated_complete_classic_print_can_keep_auto():
    evidence = hybrid.Evidence(hybrid.Catalog(CARDS), MASTER)
    report = classic()
    evidence.fuse(report)
    assert report["match_result"]["auto_accept"]
    for field in ("rarity_auto_accept", "identity_confident", "language_confidence", "edition"):
        report = classic()
        report["match_result"].pop(field)
        evidence.fuse(report)
        assert not report["match_result"]["auto_accept"]
    for key in ("first_edition", "accepted", "confidence"):
        report = classic()
        report["edition_analysis"].pop(key)
        evidence.fuse(report)
        assert not report["match_result"]["auto_accept"]


def test_multiple_rarities_require_review():
    other = card(123, "Master of Chaos", "SET-EN001")
    other.card_sets[0].set_rarity = "Rare"
    report = classic()
    hybrid.Evidence(hybrid.Catalog(dict(CARDS, de=[other])), MASTER).fuse(report)
    assert not report["match_result"]["auto_accept"]


def test_model_never_supplies_print(monkeypatch):
    hit = hybrid.Evidence(hybrid.Catalog(CARDS), [["Master of Chaos"], ["SET-EN001"]])
    monkeypatch.setattr(hybrid, "qwen_read", lambda *_: ("Master of Chaos", "SET-DE001", None))
    hit.ask_model(None)
    report = classic()
    hit.fuse(report)
    assert not report["match_result"]["auto_accept"]
    assert report["match_result"]["suggestion"]["set_code"] is None


@pytest.mark.parametrize("status,expected", [(200, ("Master of Chaos", "?", "Master of Chaos")), (302, None)])
def test_qwen_uses_numeric_loopback_no_redirects_no_stat_codes(monkeypatch, status, expected):
    connection = MagicMock()
    monkeypatch.setattr(local_readers.http.client, "HTTPConnection", connection)
    monkeypatch.setattr(local_readers, "_jpeg", lambda *_: b"AAA")
    reply = connection.return_value.getresponse.return_value
    reply.status = status
    fields = dict(title="Master of Chaos", code="LINK-2", letter="A")
    reply.read.return_value = json.dumps({"choices": [{"message": {"content": json.dumps(fields)}}]})
    assert local_readers.LocalModel().read(None, ["Master of Chaos"]) == expected
    connection.assert_called_once_with("127.0.0.1", 18093, timeout=6)
    assert connection.return_value.request.call_count == 1


@pytest.mark.parametrize("shape", [(720, 1280), (1280, 720), (480, 640)])
def test_dark_placement_does_not_change_raw_frame_or_admit_wrong_extra(shape):
    pytest.importorskip("cv2")
    frame = np.full((*shape, 3), 5, np.uint8)
    frame[:, :shape[1]//2] = 62
    brighter = hybrid.enhance(frame)
    assert brighter.shape == frame.shape and brighter.max() > 200 and frame.max() == 62
    assert hybrid.same_placement(frame, frame.copy())
    assert not hybrid.same_placement(frame, np.flip(frame, axis=1))


def test_fast_live_worker_to_manual_review(monkeypatch, tmp_path):
    cv2 = pytest.importorskip("cv2")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(manager.ygo_service, "_cards_cache", CARDS)
    m = manager.ScannerManager()
    m.debug_state = ScanDebugReport()
    m.running, m.paused = True, False
    m._classic_scan = MagicMock(side_effect=AssertionError("unexpected classic pass"))
    monkeypatch.setattr(hybrid.vision, "read", lambda _: MASTER)
    frame = np.full((480, 640, 3), 100, np.uint8)
    options = dict(hybrid_scan=True, gate_reason="possible_copy", save_raw_scan=False)
    m.submit_frame_bytes(cv2.imencode(".jpg", frame)[1].tobytes(), options)

    def stop(event, *_):
        if event == "scan_finished":
            m.running = False

    m._emit = stop
    m._worker()
    result = m.get_latest_result()
    assert not result["auto_accept"] and result["review_reason"] == "possible_copy"
    assert result["set_code"] == "SET-EN001" and result["language"] == "Unknown"
    queue = ReviewQueueService(storage_path=None)
    item = queue.enqueue_scan_result(result, default_first_ed=True)
    assert item.edition == "Unknown" and item.card_id == 123 and not item.candidates
    assert not queue.batch_accept_above_threshold(0)
    override = dict(card_id=123, name=item.name, set_code="SET-EN001", rarity="Ultra Rare", language="EN")
    with pytest.raises(ValueError):
        queue.resolve_item(item.id, manual_override=override)
    override.update(edition="Unlimited", first_edition=False)
    with pytest.raises(ValueError):
        queue.batch_resolve([item.id], override=override)
    with pytest.raises(ValueError):
        queue.resolve_item(item.id, manual_override=dict(override, language="DE"))
    assert queue.resolve_item(item.id, manual_override=override).card_id == 123


def test_fallback_during_warmup_and_deferred_lookup(monkeypatch, tmp_path):
    pytest.importorskip("cv2")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(manager.ygo_service, "_cards_cache", CARDS)
    m = manager.ScannerManager()
    m.paused = False
    m._classic_scan = MagicMock(side_effect=[classic(), {}])
    monkeypatch.setattr(hybrid.vision, "read", lambda _: None)
    frame = np.full((480, 640, 3), 100, np.uint8)
    report = m._process_scan(frame, {"hybrid_scan": True})
    assert not report["match_result"]["auto_accept"]
    monkeypatch.setattr(manager.ygo_service, "_cards_cache", {})
    pending = m._process_scan(frame, {"hybrid_scan": True})
    assert pending["hybrid_pending"]
    m.find_best_match = AsyncMock(return_value=classic()["match_result"])
    m.lookup_queue.put(dict(pending, ocr_result=classic()["best_ocr"].model_dump()))
    asyncio.run(m.process_pending_lookups())
    result = m.get_latest_result()
    assert not result["auto_accept"] and result["hybrid"]


def test_vision_warm_is_single_and_nonblocking(monkeypatch):
    import threading
    reader = local_readers.VisionReader()
    monkeypatch.setattr(local_readers.sys, "platform", "darwin")
    # Exercise the actual warmup thread without requiring the optional
    # OpenCV renderer on lightweight CI.
    renderer = NS(putText=MagicMock(), FONT_HERSHEY_SIMPLEX=0, LINE_AA=16)
    monkeypatch.setitem(local_readers.sys.modules, "cv2", renderer)
    done = threading.Event()
    exchange = MagicMock(side_effect=lambda _: done.wait(1) and MASTER)
    monkeypatch.setattr(reader, "_exchange", exchange)
    monkeypatch.setattr(local_readers, "_jpeg", lambda *_: b"AAA")
    assert reader.read(None) is None
    assert reader.read(None) is None and reader.status == "warming"
    done.set()
    assert reader._warming.acquire(timeout=2)
    reader._warming.release()
    assert reader.status == "ready" and exchange.call_count == 1
    assert renderer.putText.called
    exchange.side_effect = TimeoutError
    assert reader.read(None) is None and reader.status == "unavailable"
    assert reader.read(None) is None and exchange.call_count == 2


def test_dark_upside_down_no_contour_to_catalog_review(monkeypatch, tmp_path):
    pytest.importorskip("cv2")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(manager.ygo_service, "_cards_cache", CARDS)
    m = manager.ScannerManager()
    m.paused = False
    m._classic_scan = MagicMock(return_value={"no_card_detected": True})
    frame = np.full((480, 640, 3), 5, np.uint8)
    frame[:100] = 62
    native = MagicMock(side_effect=[[[], []], [["Master of Chaos"], []]])
    monkeypatch.setattr(hybrid.vision, "read", native)
    model = MagicMock(return_value=("Master of Chaos", "?", "Master of Chaos"))
    monkeypatch.setattr(hybrid, "qwen_read", model)
    report = m._process_scan(frame, dict(hybrid_scan=True, hybrid_qwen=True, hybrid_thorough=True))
    assert m._classic_scan.call_args.args[0] is frame and frame.max() == 62
    assert model.call_args.args[0][-1].max() > 200
    assert not report["no_card_detected"] and not report["match_result"]["auto_accept"]
    suggestion = report["match_result"]["suggestion"]
    assert suggestion["card_id"] == 123 and suggestion["set_code"] is None


def test_unique_local_model_title_alone_cannot_choose_printing(monkeypatch):
    hit = hybrid.Evidence(hybrid.Catalog(CARDS), [[], []])
    monkeypatch.setattr(hybrid, "qwen_read", lambda *_: ("Master of Chaos", "SET-EN001", None))
    hit.ask_model(None)
    report = {"no_card_detected": True}
    hit.fuse(report)
    assert not report["no_card_detected"]
    assert report["match_result"]["suggestion"]["card_id"] == 123
    assert report["match_result"]["suggestion"]["set_code"] is None
    assert not report["match_result"]["auto_accept"]


def test_queued_upload_preview_and_manual_print_change():
    from src.ui.scan import ScanPage
    from src.ui.components.uncertainty_review import UncertaintyReviewPanel
    page = ScanPage.__new__(ScanPage)
    page.hybrid_scan = True
    page.capture_previews = NS(page_id="unique-page")
    opts = page._hybrid_options(queued=True)
    assert opts["preview_page"] == "unique-page" and opts["hybrid_thorough"]
    panel = UncertaintyReviewPanel.__new__(UncertaintyReviewPanel)
    for field in ("override_set_code", "override_rarity"):
        panel.override_printings = [dict(set_code="SET-EN001", rarity="Rare", variant_id="test", image_id=123)]
        panel.render_body = MagicMock()
        panel._select_printing(0)
        assert panel.override_variant_id == "test"
        panel._edit_print_field(field, "change")
        assert panel.override_variant_id is None and panel.override_image_id is None


@pytest.mark.parametrize("fast, reader", [("ready", "Apple Vision fast"), ("unavailable", "Conventional OCR")])
@pytest.mark.parametrize("status", ["warming", "unavailable"])
def test_hybrid_fallback_discloses_catalog_auto_adds(fast, reader, status):
    pair = local_readers.VisionPair()
    pair.fast.status = fast
    pair.accurate.status = status
    assert reader in pair.detail and status in pair.detail
    assert "verified catalog prints may auto-add" in pair.detail
    assert "review only" not in pair.detail


def test_accurate_reader_warming_and_failure_leave_fast_available():
    pair = local_readers.VisionPair()
    pair.fast = MagicMock(status="ready")
    pair.fast.read.return_value = MASTER
    pair.accurate = MagicMock(status="warming")
    assert pair.read(None) == MASTER and "warming" in pair.detail
    pair.accurate.read.assert_not_called()
    pair.accurate.status = "ready"
    pair.accurate.read.side_effect = [[["Chaos Sorcerer"], []], None]
    assert pair.read(None) == [["Chaos Sorcerer"], []]
    assert pair.read(None) == MASTER


@pytest.mark.parametrize("outcome,reason", [
    ("classic", "dim_review"), ("hybrid", "dim_review"), ("boost", "dim_review"),
    ("repeat", "same_card_again"), ("possible", "possible_copy"),
    ("copy", "dim_possible_copy"), ("deferred", "dim_review"),
    ("no_card", "unrecognized_capture"), ("empty", "unrecognized_capture"),
    ("error", "capture_error"), ("lookup_error", "capture_error"),
])
def test_accepted_placement_survives_worker_and_requires_manual_review(monkeypatch, tmp_path, outcome, reason):
    cv2 = pytest.importorskip("cv2")
    from src.services.scanner.previews import CapturePreviews

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(manager.ygo_service, "_cards_cache", CARDS)
    m = manager.ScannerManager()
    previews = CapturePreviews()
    m.debug_state = ScanDebugReport()
    m.running, m.paused = True, False
    m._classic_scan = MagicMock(return_value=classic())
    monkeypatch.setattr(hybrid.vision, "read", lambda _: MASTER)
    opts = dict(hands_free=True, preview_page=previews.page_id, save_raw_scan=False,
                hybrid_scan=outcome == "hybrid", hybrid_thorough=True, gate_reason="new_card")
    if outcome in ("classic", "hybrid", "deferred"):
        opts["gate_reason"] = "dim_review"
    elif outcome in ("repeat", "possible"):
        opts["gate_reason"] = reason
    elif outcome in ("boost", "copy"):
        opts.update(dim_hint=True, gate_reason="possible_copy" if outcome == "copy" else "new_card")
    if outcome in ("deferred", "lookup_error"):
        m._classic_scan.return_value = {"best_ocr": classic()["best_ocr"]}
        m.find_best_match = AsyncMock(return_value=classic()["match_result"])
        if outcome == "lookup_error":
            m.find_best_match.side_effect = RuntimeError("lookup")
    if outcome == "no_card":
        m._classic_scan.return_value = {"no_card_detected": True}
    if outcome == "empty":
        m._classic_scan.return_value = {}
    if outcome == "error":
        m._classic_scan.side_effect = RuntimeError("recognizer")

    frame = np.full((480, 640, 3), 40, np.uint8)
    m.submit_frame_bytes(cv2.imencode(".jpg", frame)[1].tobytes(), opts)

    def stop(event, *_):
        if event == "scan_finished":
            m.running = False

    m._emit = stop
    m._worker()
    asyncio.run(m.process_pending_lookups())
    res = m.get_latest_result()
    assert res["from_placement"]
    assert res["review_reason"] == reason and not res["auto_accept"]
    assert m.get_latest_result() is None
    assert res["hybrid"] and res["language"] == res["edition"] == "Unknown"
    queue = ReviewQueueService(storage_path=None)
    item = queue.enqueue_scan_result(res, thumbnail_bytes=previews.take(res["preview_key"]))
    assert item.thumbnail_bytes and not queue.batch_accept_above_threshold(0)
    if outcome in ("error", "lookup_error", "no_card", "empty"):
        assert not item.card_id and not item.set_code
    else:
        assert item.card_id == 123


def test_effect_and_stat_retrieval_needs_distinctive_text_and_title_fragment():
    winner = card(123, "Silent Chain Dragon", "SET-EN001")
    rival = card(234, "Violet Chain Dragon", "SET-EN002")
    for item in (winner, rival):
        item.atk, item.def_ = 2700, 1300
    winner.desc = "Return two floating lanterns to your deck, then discard a card to draw two new cards."
    rival.desc = "Reveal three treasures from your hand to destroy an opposing spell."
    catalog = hybrid.Catalog({"en": [winner, rival]})
    lines = ["CHAIN DRAG", "Return two floating lanterns", "to your Deck, then discard a card to draw",
             "ATK/2700 DEF/1300"]
    hit = hybrid.Evidence(catalog, [lines, []])
    assert hit.supported_ids() == {123} and not hit.exact_ids()
    report = classic()
    hit.fuse(report)
    assert not report["match_result"]["auto_accept"]
    assert report["match_result"]["suggestion"]["set_code"] is None
    for weak in (lines[:-1], lines[:1] + lines[-1:], ["Unreadable"] + lines[1:],
                 lines + ["ATK/3000 DEF/2500"]):
        assert not hybrid.Evidence(catalog, [weak, []]).supported_ids()
    rival.desc = winner.desc
    ambiguous = hybrid.Catalog({"en": [winner, rival]})
    assert not hybrid.Evidence(ambiguous, [lines, []]).supported_ids()


def test_shared_title_suffix_and_unverified_art_abstain():
    report = classic()
    report["match_result"].update(identity_confident=False, auto_accept=False)
    hit = hybrid.Evidence(hybrid.Catalog(CARDS), [["OF CHAOS"], []])
    hit.fuse(report)
    assert not report["match_result"]["suggestion"]["card_id"]
    assert not report["match_result"]["auto_accept"]
    assert not report["match_result"]["candidates"]


def test_dim_auxiliary_recovers_identity_only_after_alignment(tmp_path, monkeypatch):
    cv2 = pytest.importorskip("cv2")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(manager.ygo_service, "_cards_cache", CARDS)
    m = manager.ScannerManager()
    m.paused = False
    m._classic_scan = MagicMock(side_effect=AssertionError("unexpected classic pass"))
    prev = cv2.resize(np.random.default_rng(16).integers(0, 90, (30, 20, 3), dtype=np.uint8), (480, 720))
    primary = cv2.GaussianBlur(prev, (15, 15), 3)
    native = MagicMock(side_effect=[[[], []], [[], []], MASTER])
    monkeypatch.setattr(hybrid.vision, "read", native)
    report = m._process_scan(primary, dict(hybrid_scan=True, hands_free=True), extra_frames=[prev])
    match = report["match_result"]
    assert native.call_args_list[0].args[0] is primary
    assert native.call_args_list[2].args[0] is prev
    assert match["hybrid"]["frames"] == 2 and not match["auto_accept"]
    assert match["suggestion"]["card_id"] == 123 and not match["suggestion"]["set_code"]


def test_fast_fallback_never_authorizes_classic_add(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(manager.ygo_service, "_cards_cache", CARDS)
    pair = local_readers.VisionPair()
    pair.fast = MagicMock(status="ready")
    pair.fast.read.return_value = MASTER
    pair.accurate = MagicMock(status="unavailable")
    monkeypatch.setattr(hybrid, "vision", pair)
    m = manager.ScannerManager()
    m.paused = False
    m._classic_scan = MagicMock(return_value=classic())
    opts = dict(hybrid_scan=True, hybrid_thorough=True)
    match = m._process_scan(np.zeros((500, 300, 3), np.uint8), opts)["match_result"]
    assert pair.used_fast and pair.status != "ready"
    assert not match["auto_accept"] and match["hybrid"]


def test_worker_holds_camera_fifo_only_while_warming(monkeypatch, tmp_path):
    import time
    monkeypatch.chdir(tmp_path)
    pair = local_readers.VisionPair()
    monkeypatch.setattr(hybrid, "vision", pair)
    pair.accurate.status = "warming"
    pair.accurate.warm_deadline = time.monotonic() + 10
    m = manager.ScannerManager()
    m.max_queue_size = 3
    opts = dict(hands_free=True, hybrid_scan=True, wait_for_vision=True)
    first, second = [m.submit_frame_bytes(b"jpeg", opts) for _ in range(2)]
    assert m._next_ready_request() is None
    assert m.inference_lock.acquire(False)
    m.inference_lock.release()
    manual = m.submit_frame_bytes(b"jpeg", {})
    assert m.capture_capacity() == (3, 3)
    assert m.submit_frame_bytes(b"jpeg", opts) is None
    assert m._next_ready_request().id == manual
    assert m.scan_queue.pop(0).id == manual
    assert m._next_ready_request() is None
    pair.accurate.warm_deadline = time.monotonic() - 1
    assert m._next_ready_request().id == first
    pair.accurate.warm_deadline = time.monotonic() + 10
    for status in ("unsupported", "unavailable", "ready"):
        pair.accurate.status = status
        assert m._next_ready_request().id == first
        assert [x.id for x in m.scan_queue] == [first, second]


def test_individual_vision_error_does_not_discard_warm_reader(monkeypatch):
    reader = local_readers.VisionReader(accurate=True)
    reader.status = "ready"
    monkeypatch.setattr(local_readers.sys, "platform", "darwin")
    monkeypatch.setattr(local_readers, "_jpeg", lambda *_: b"AAA")
    monkeypatch.setattr(reader, "_exchange", MagicMock(side_effect=[[], MASTER]))
    assert reader.read(None) is None
    assert reader.status == "ready" and reader.read(None) == MASTER


def test_per_image_failure_vetoes_auto_even_with_an_exact_fast_read(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(manager.ygo_service, "_cards_cache", CARDS)
    monkeypatch.setattr(local_readers.sys, "platform", "darwin")
    # Only image codecs are optional here. Keep real reader selection,
    # response validation, catalog fusion and auto-acceptance policy.
    monkeypatch.setattr(local_readers, "_jpeg", lambda *_: b"AAA")
    monkeypatch.setattr(hybrid, "enhance", lambda frame: frame)
    pair = local_readers.VisionPair()
    pair.fast.status = pair.accurate.status = "ready"
    monkeypatch.setattr(pair.fast, "_exchange", MagicMock(return_value=MASTER))
    monkeypatch.setattr(pair.accurate, "_exchange", MagicMock(side_effect=[[], MASTER, ["invalid"]]))
    monkeypatch.setattr(hybrid, "vision", pair)
    m = manager.ScannerManager()
    m.paused = False
    m._classic_scan = MagicMock(side_effect=lambda *_: classic())
    opts = dict(hybrid_scan=True, hybrid_thorough=True)
    frame = np.zeros((500, 300, 3), np.uint8)
    failed = m._process_scan(frame, opts)["match_result"]
    assert not failed["auto_accept"] and failed["hybrid"]
    assert pair.accurate.status == "ready" and pair.used_fast
    assert m._process_scan(frame, opts)["match_result"]["auto_accept"]
    assert not pair.used_fast
    assert not m._process_scan(frame, opts)["match_result"]["auto_accept"]
    assert pair.accurate.status == "unavailable"


def test_enhanced_print_needs_identity_and_never_promotes_or_double_counts():
    catalog = hybrid.Catalog(CARDS)
    hit = hybrid.Evidence(catalog, [["Master of Chaos"], []])
    hit.add_frame(MASTER, same_photo=True)
    score = hit.scores[123]
    hit.add_frame(MASTER, same_photo=True)
    assert hit.frames == 1 and hit.scores[123] == score
    report = classic()
    hit.fuse(report)
    match = report["match_result"]
    assert match["suggestion"]["set_code"] == "SET-EN001"
    assert not match["auto_accept"]
    absent = hybrid.Evidence(catalog, [[], []])
    absent.add_frame([[], ["SET-EN001"]], same_photo=True)
    report = {}
    absent.fuse(report)
    assert not report["match_result"]["suggestion"]["set_code"]


@pytest.mark.parametrize("prior", [False, True])
def test_enhancement_print_conflict_with_native_or_previous_photo(prior):
    catalog = hybrid.Catalog(CARDS)
    catalog.prints["SET-DE001"] = {(123, "Rare", 123, "other")}
    title = [["Master of Chaos"], []]
    conflicting = [["Master of Chaos"], ["SET-DE001"]]
    hit = hybrid.Evidence(catalog, title if prior else conflicting)
    hit.add_frame(MASTER, same_photo=True)
    if prior:
        hit.add_frame(conflicting)
    report = classic()
    hit.fuse(report)
    match = report["match_result"]
    assert match["hybrid"]["conflict"] and not match["auto_accept"]
    assert not match["suggestion"]["set_code"]


def test_removal_follows_id_after_manual_queue_bypass(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(hybrid, "vision", NS(holding_placements=True))
    m = manager.ScannerManager()
    a, b = [m.submit_frame_bytes(b"jpeg", dict(wait_for_vision=True)) for _ in range(2)]
    manual = m.submit_frame_bytes(b"jpeg", {})
    assert m._next_ready_request().id == manual
    assert m.remove_scan_request(b)
    assert not m.remove_scan_request(b)
    assert [r.id for r in m.scan_queue] == [manual, a]


def test_deletion_between_peek_and_worker_claim_skips_decoding(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    m = manager.ScannerManager()
    rid = m.submit_frame_bytes(b"jpeg", {})
    peek = m._next_ready_request

    def delete_after_peek():
        selected = peek()
        assert m.remove_scan_request(rid)
        m.running = False
        return selected

    m.running, m.paused = True, False
    m._next_ready_request = delete_after_peek
    m._decode_task_frames = MagicMock(return_value=[])
    m._worker()
    m._decode_task_frames.assert_not_called()
    assert not m.scan_queue


def test_repeated_vision_failures_open_circuit_without_disabling_one_image(monkeypatch):
    reader = local_readers.VisionReader(accurate=True)
    reader.status = "ready"
    monkeypatch.setattr(local_readers.sys, "platform", "darwin")
    monkeypatch.setattr(local_readers, "_jpeg", lambda *_: b"AAA")
    exchange = MagicMock(side_effect=[[], MASTER, [], [], []])
    monkeypatch.setattr(reader, "_exchange", exchange)
    assert reader.read(None) is None and reader.read(None) == MASTER
    for _ in range(2):
        assert reader.read(None) is None and reader.status == "ready"
    assert reader.read(None) is None and reader.status == "unavailable"
    assert reader.read(None) is None and exchange.call_count == 5


def test_exposed_footer_cannot_win_against_exact_primary_heading():
    hit = hybrid.Evidence(hybrid.Catalog(CARDS), [["Master of Chaos", "00000234"], []])
    report = classic()
    report["match_result"]["candidates"][0].update(card_id=234, set_code="SET-EN002")
    hit.fuse(report)
    match = report["match_result"]
    assert match["suggestion"]["card_id"] == 123 and not match["suggestion"]["set_code"]
    assert match["hybrid"]["conflict"] and not match["auto_accept"]


def test_camera_reader_tilted_title_and_non_numeric_catalog_suffix():
    pytest.importorskip("cv2")
    from src.services.scanner.camera_read import read
    words = [NS(value=text, confidence=.98, geometry=((x, y), (x+.18, y+.10)))
             for text, x, y in (("MASTER", .1, .10), ("OF", .31, .14), ("CHAOS", .52, .18))]
    raw = NS(pages=[NS(blocks=[NS(lines=[NS(words=words)])])])
    scanner = NS(_run_ocr_on_crop=MagicMock(side_effect=[
        ([], [], raw), (["MVP1-ENG50", "SET-EN001", "LINK-2"], [.86, .99, 1], None)]))
    zones, codes = read(scanner, np.zeros((720, 480, 3), np.uint8), hybrid.Catalog(CARDS))
    assert zones == [["masterofchaos"], ["MVP1-ENG50", "SET-EN001"]]
    assert set(codes) == set(zones[1])


@pytest.mark.parametrize("case", [
    "verified", "limited_prior", "identity_only", "passcode_only", "missing", "duplicate", "mismatch", "offset",
    "dim_review", "possible_copy", "same_card_again", "conflict", "low_score", "unlimited",
    "catalog_only", "calibrated_veto", "bare_edition", "wrong_finish", "single_warp", "misoriented", "prior_only", "fallback",
])
def test_actual_pair_dispatch_keeps_weak_fields_manual(case, tmp_path, monkeypatch):
    pytest.importorskip("cv2")
    from src.services.scanner import camera_read
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(manager.ygo_service, "_cards_cache", CARDS)
    rng = np.random.default_rng(42)
    frame = rng.integers(30, 230, (80, 60, 3), np.uint8).repeat(8, 0).repeat(8, 1)
    prior = (frame.astype(int) + rng.integers(-9, 10, frame.shape)).astype("uint8")
    if case == "duplicate":
        prior = frame.copy()
    if case == "offset":
        prior = frame + 1
    if case == "mismatch":
        prior = 255 - frame
    native = [["Master of Chaos"], []]
    if case == "passcode_only":
        native = [["00000123"], []]
    elif case in ("missing", "duplicate", "mismatch", "offset"):
        native = MASTER
    elif case == "fallback":
        native = None
    monkeypatch.setattr(hybrid, "vision", NS(read=lambda _: native, used_fast=False))
    if case == "limited_prior":
        reads = iter([native, [["Master of Chaos", "LIMITED", "EDITION"], []]])
        monkeypatch.setattr(hybrid, "vision", NS(read=lambda _: next(reads), used_fast=False))
    primary_code = "SET-EN001"

    def read(_scanner, image, _catalog):
        code = "SET-EN002" if case == "conflict" and image is prior else primary_code
        if case == "identity_only" or (case == "prior_only" and image is frame):
            return [["masterofchaos"], []], {}
        return [["masterofchaos"], [code]], {code: .82 if case == "low_score" else .99}

    monkeypatch.setattr(camera_read, "read", read)
    scanner = manager.ScannerManager()
    scanner.paused = False
    monkeypatch.setattr(scanner._state, "scanner", NS(get_doctr=MagicMock()))
    verified = classic()
    verified.update(frame_count=1 if case == "single_warp" else 2, orientation_angle=90 if case == "misoriented" else 0)
    if case != "catalog_only":
        verified["rarity_analysis"] = dict(visual_tier="Rare" if case == "wrong_finish" else "Ultra Rare",
                                           temporal_support=True, rarity_confidence=.99,
                                           rarity_auto_accept=case != "calibrated_veto", ambiguity=False)
    if case != "unlimited":
        verified["edition_analysis"].update(edition="1st Edition", first_edition=True, ink_ratio=.11)
        verified["match_result"]["edition"] = "1st Edition"
        verified["best_ocr"].roi_1st_ed_text = "Edition" if case == "bare_edition" else "1st Edition"
    scanner._classic_scan = MagicMock(return_value=verified)
    gate = case if case in ("dim_review", "possible_copy", "same_card_again") else "new_card"
    opts = dict(hands_free=True, hybrid_scan=True, tracks=["doctr"], camera_title_review=True, gate_reason=gate)
    report = scanner._process_scan(frame, opts, extra_frames=None if case == "missing" else [prior])
    match = report["match_result"]
    assert match["auto_accept"] is (case == "verified")
    if case == "verified":
        assert match["hybrid_verified"] and scanner._classic_scan.call_count == 1
    else:
        assert match["hybrid"] and not match["candidates"]
        if case in ("conflict", "prior_only", "identity_only"):
            assert not match["suggestion"]["set_code"]
        if case in ("unlimited", "catalog_only", "wrong_finish", "misoriented"):
            assert match["hybrid"]["confirmed_code"] == primary_code


def test_reencoded_primary_is_not_an_independent_placement_sample():
    cv2 = pytest.importorskip("cv2")
    from src.services.scanner.camera_read import independent

    def jpeg(array, quality):
        data = cv2.imencode(".jpg", array, [cv2.IMWRITE_JPEG_QUALITY, quality])[1]
        return cv2.imdecode(data, cv2.IMREAD_COLOR)

    pattern = np.random.default_rng(42).integers(20, 230, (192, 108, 3), dtype="uint8")
    main = jpeg(cv2.resize(pattern, (1080, 1920)), 94)
    earlier = jpeg(cv2.resize(main, (720, 1280), interpolation=cv2.INTER_AREA), 82)
    assert hybrid.same_placement(main, earlier)
    assert not independent(main, earlier)


def test_one_confusable_prefix_needs_title_and_unique_local_alignment(tmp_path, monkeypatch):
    pytest.importorskip("cv2")
    from src.services.scanner.camera_read import aligned_identity
    from src.services.scanner import finish_evidence

    catalog = hybrid.Catalog({"en": [card(123, "Master of Chaos", "AB05-EN001")]})
    (tmp_path / "123.jpg").touch()
    align = MagicMock(return_value=None)
    monkeypatch.setattr(finish_evidence, "_align", align)
    assert aligned_identity(None, tmp_path, catalog, "chaos", "AB0S-EN001") is None
    align.return_value = object()
    assert aligned_identity(None, tmp_path, catalog, "chaos", "AB0S-EN001") == 123
    assert aligned_identity(None, tmp_path, catalog, "chaos", "AB0S-DE001") is None
    assert aligned_identity(None, tmp_path, catalog, "unrelated", "AB0S-EN001") is None
    catalog.prints["ABOS-EN001"] = {(456, "Rare", 456, "other")}
    assert aligned_identity(None, tmp_path, catalog, "chaos", "AB0S-EN001") is None


def test_missing_cached_reader_stays_local_and_retains_native_identity(tmp_path, monkeypatch):
    pytest.importorskip("cv2")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(manager.ygo_service, "_cards_cache", CARDS)
    monkeypatch.setattr(hybrid, "vision", NS(read=lambda _: MASTER, used_fast=False))
    scanner = manager.ScannerManager()
    scanner.paused = False
    local = MagicMock(side_effect=FileNotFoundError())
    monkeypatch.setattr(scanner._state, "scanner", NS(get_doctr=local))
    scanner._classic_scan = MagicMock(side_effect=AssertionError("unexpected conventional model load"))
    image = np.zeros((640, 480, 3), np.uint8)
    image[240:360, 120:340] = 220
    opts = dict(hands_free=True, hybrid_scan=True, tracks=["doctr"], camera_title_review=True,
                gate_reason="new_card", hybrid_thorough=True)
    result = scanner._process_scan(image, opts, extra_frames=[image.copy()])["match_result"]
    local.assert_called_once_with(local_only=True)
    assert result["suggestion"]["card_id"] == 123 and not result["auto_accept"]
    scanner._classic_scan.assert_not_called()

def test_discarded_duplicate_does_not_promote_weak_strip():
    hit = hybrid.Evidence(hybrid.Catalog(CARDS), [["Master of Chaos"], []])
    hit.add_camera_pair((MASTER, {"SET-EN001": .01}), None)
    report = {}
    hit.fuse(report)
    assert not report["match_result"]["suggestion"]["set_code"]


@pytest.mark.parametrize("native,fast", [(None, False), ([[], []], True), ([["Master of Chaos"], []], False)])
def test_single_live_frame_uses_local_strips_for_review_only(monkeypatch, tmp_path, native, fast):
    pytest.importorskip("cv2")
    from src.services.scanner import camera_read, catalog_print

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(manager.ygo_service, "_cards_cache", CARDS)
    monkeypatch.setattr(hybrid, "vision", NS(read=lambda _: native, used_fast=fast))
    strip = MagicMock(return_value=([["masterofchaos"], ["SET-EN001"]], {"SET-EN001": .99}))
    monkeypatch.setattr(camera_read, "read", strip)
    verify = MagicMock()
    monkeypatch.setattr(catalog_print, "verify", verify)
    scanner = manager.ScannerManager()
    scanner.paused = False
    local = MagicMock()
    monkeypatch.setattr(scanner._state, "scanner", NS(get_doctr=local))
    image = np.zeros((720, 1280, 3), np.uint8)
    opts = dict(hands_free=True, hybrid_scan=True, tracks=["doctr"], camera_title_review=True,
                gate_reason="new_card")
    result = scanner._process_scan(image, opts)["match_result"]
    strip.assert_called_once()
    local.assert_called_once_with(local_only=True)
    verify.assert_not_called()
    assert result["suggestion"]["set_code"] == "SET-EN001"
    assert result["hybrid"]["frames"] == 1
    assert not result["auto_accept"] and not result["candidates"]


@pytest.mark.parametrize("case", ["fast", "accurate", "frozen", "mixed", "native_error", "missing_cache"])
def test_rejected_camera_prior_is_isolated_even_in_thorough_mode(monkeypatch, tmp_path, case):
    pytest.importorskip("cv2")
    from src.services.scanner import camera_read, catalog_print

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(manager.ygo_service, "_cards_cache", CARDS)
    image = np.full((720, 480, 3), 130, np.uint8)
    prior = image.copy() if case == "frozen" else 255 - image
    extras = [prior, image] if case == "mixed" else [prior]
    monkeypatch.setattr(hybrid, "same_placement", lambda *_: case in ("frozen", "mixed"))
    monkeypatch.setattr(camera_read, "independent", lambda *_: case != "frozen")
    native = MagicMock(return_value=None if case == "fast" else MASTER)
    if case == "native_error":
        native.side_effect = RuntimeError()
    monkeypatch.setattr(hybrid, "vision", NS(read=native, used_fast=case == "fast"))
    strip = MagicMock(return_value=([["masterofchaos"], ["SET-EN001"]], {"SET-EN001": .99}))
    monkeypatch.setattr(camera_read, "read", strip)
    verify = MagicMock()
    monkeypatch.setattr(catalog_print, "verify", verify)
    scanner = manager.ScannerManager()
    scanner.paused = False
    local = MagicMock(side_effect=FileNotFoundError() if case == "missing_cache" else None)
    monkeypatch.setattr(scanner._state, "scanner", NS(get_doctr=local))
    scanner._classic_scan = MagicMock(return_value=classic())
    opts = dict(hands_free=True, hybrid_scan=True, tracks=["doctr"], camera_title_review=True,
                gate_reason="new_card", hybrid_thorough=True)
    match = scanner._process_scan(image, opts, extra_frames=extras)["match_result"]
    native.assert_called_once()
    assert native.call_args.args[0] is image
    if case not in ("native_error", "missing_cache"):
        strip.assert_called_once()
        assert strip.call_args.args[1] is image
    if case != "missing_cache":
        scanner._classic_scan.assert_called_once()
        assert scanner._classic_scan.call_args.args[3] is None
    verify.assert_not_called()
    assert match["suggestion"]["card_id"] == 123 and match["hybrid"]["frames"] == 1
    assert not match["auto_accept"] and not match["candidates"]


@pytest.mark.parametrize("case", ["shared", "unrelated", "exact", "prior", "known_code", "other_code"])
def test_partial_title_checked_against_aligned_strip_without_confirming_print(monkeypatch, tmp_path, case):
    pytest.importorskip("cv2")
    from src.services.scanner import camera_read

    monkeypatch.chdir(tmp_path)
    name = "Hidden Fortress" if case == "unrelated" else "Moonlit Knight Dragon"
    cards = {"en": [card(123, "Moonlit Knight", "SET-EN001"), card(234, name, "BOX1-EN002")]}
    catalog = hybrid.Catalog(cards)
    monkeypatch.setattr(manager.ygo_service, "_cards_cache", cards)
    # Three look-alike edits from BOX1-EN002: beyond the #666 confusion correction (max 2),
    # so the strip stays an unreadable fragment for this test.
    raw = "SET-EN001" if case == "known_code" else "BOXI-ENOO2"
    native = [[], ["XYZ-EN004"]] if case == "other_code" else [[], []]
    evidence = hybrid.Evidence(catalog, native)
    heading = "moonlitknight" if case == "exact" else "moonlitknightf"
    scanner = manager.ScannerManager()
    monkeypatch.setattr(scanner._state, "scanner", NS(get_doctr=MagicMock()))
    monkeypatch.setattr(camera_read, "read", lambda *_: ([[heading], [raw]], {raw: .95}))
    lookup = MagicMock(return_value=234)
    monkeypatch.setattr(camera_read, "identity_from_strip", lookup)
    frame = np.zeros((720, 480, 3), np.uint8)
    prior = frame.copy() if case == "prior" else None
    assert scanner._read_camera_pair(frame, prior, evidence)
    report = {"match_result": {}}
    evidence.fuse(report)
    match = report["match_result"]
    if case in ("shared", "unrelated"):
        lookup.assert_called_once()
        if case == "shared":
            assert match["suggestion"]["card_id"] == 234 and match["hybrid"]["conflict"]
        else:
            assert match["suggestion"]["card_id"] is None
        assert not match["suggestion"].get("set_code") and not match["hybrid"].get("finish")
    else:
        lookup.assert_not_called()
        assert match["suggestion"]["card_id"] == 123
    assert not match["auto_accept"] and not match["candidates"]
