"""Art verification of scan candidates (#626): calibrated "not sure" and candidate reordering."""
import os
import types

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from src.services.scanner import verify as V  # noqa: E402


def _card(color):
    img = np.zeros((875, 600, 3), np.uint8)
    img[:] = color
    return img


def _embed_by_color(img):
    """Fake embedding: the mean colour of the art crop (distinct colours -> distinct cards)."""
    return img.reshape(-1, 3).mean(axis=0) + 1.0


def _write(dirpath, image_id, color):
    path = os.path.join(dirpath, f"{image_id}.jpg")
    cv2.imwrite(path, _card(color))
    return path


def test_confident_when_art_matches_one_candidate(tmp_path):
    _write(tmp_path, 1, (200, 10, 10))
    _write(tmp_path, 2, (10, 200, 10))
    v = V.ArtVerifier(_embed_by_color, images_dir=str(tmp_path), fetch=False)
    verdict = v.verify(_card((200, 10, 10)), [(2, [(2, None)]), (1, [(1, None)])])
    assert verdict.card_id == 1 and verdict.confident
    assert verdict.score > 0.99 and verdict.margin > V.VERIFY_MIN_MARGIN


def test_not_sure_when_candidates_are_too_close(tmp_path):
    _write(tmp_path, 1, (200, 10, 10))
    _write(tmp_path, 2, (198, 12, 10))
    v = V.ArtVerifier(_embed_by_color, images_dir=str(tmp_path), fetch=False)
    verdict = v.verify(_card((200, 10, 10)), [(1, [(1, None)]), (2, [(2, None)])])
    assert not verdict.confident


def test_not_sure_without_references(tmp_path):
    v = V.ArtVerifier(_embed_by_color, images_dir=str(tmp_path), fetch=False)
    verdict = v.verify(_card((1, 2, 3)), [(5, [(5, "https://example.invalid/5.jpg")])])
    assert verdict.card_id is None and not verdict.confident and verdict.unverifiable == [5]


def test_upside_down_card_is_matched(tmp_path):
    ref = np.zeros((875, 600, 3), np.uint8)
    ref[:400] = (250, 0, 0)
    cv2.imwrite(str(tmp_path / "7.jpg"), ref)
    _write(tmp_path, 8, (0, 0, 250))

    def embed(img):  # position-sensitive: top half vs bottom half
        h = img.shape[0] // 2
        return np.concatenate([img[:h].mean(axis=(0, 1)), img[h:].mean(axis=(0, 1))]) + 1.0

    v = V.ArtVerifier(embed, images_dir=str(tmp_path), fetch=False)
    verdict = v.verify(cv2.rotate(ref, cv2.ROTATE_180), [(8, [(8, None)]), (7, [(7, None)])])
    assert verdict.card_id == 7 and verdict.rotation == 180


def test_fetch_is_skipped_inside_an_event_loop(tmp_path, monkeypatch):
    import asyncio

    called = []
    monkeypatch.setattr(asyncio, "run", lambda *a, **k: called.append(a))
    v = V.ArtVerifier(_embed_by_color, images_dir=str(tmp_path))

    async def inside():
        v._fetch({1: "https://example.invalid/1.jpg"})

    asyncio.new_event_loop().run_until_complete(inside())
    assert called == []


# --------------------------------------------------------------------------- manager integration

class _FakeVerifier:
    def __init__(self, verdict):
        self.verdict = verdict
        self.seen = None

    def verify(self, warped, cands):
        self.seen = cands
        return self.verdict


def _manager(monkeypatch, verdict):
    from src.services.scanner.manager import ScannerManager

    m = ScannerManager.__new__(ScannerManager)
    m.debug_state = None
    fake = _FakeVerifier(verdict)
    monkeypatch.setattr(ScannerManager, "art_verifier", lambda self: fake)
    monkeypatch.setattr(ScannerManager, "_identity_candidates",
                        lambda self, match, hits: [(c["card_id"], [(c["card_id"], None)]) for c in match["candidates"]])
    return m, fake


def _match():
    return {
        "candidates": [
            {"card_id": 1, "name": "A", "set_code": "AAA-EN001", "score": 90.0},
            {"card_id": 2, "name": "B", "set_code": "BBB-EN002", "score": 80.0},
        ],
        "auto_accept": True, "ambiguity": False, "review_reason": None, "set_code_confidence": 0.9,
    }


def test_unconfirmed_identity_is_never_auto_accepted(monkeypatch):
    m, _ = _manager(monkeypatch, V.Verdict(1, 1, 0.65, 0.01, False))
    match, report = _match(), {}
    m._verify_identity(_card((1, 1, 1)), match, report)
    assert match["auto_accept"] is False and match["review_reason"] == "not_sure"
    assert match["identity_confident"] is False and report["identity"]["card_id"] == 1


def test_art_moves_the_confirmed_card_first(monkeypatch):
    m, _ = _manager(monkeypatch, V.Verdict(2, 2, 0.9, 0.2, True))
    match = _match()
    m._verify_identity(_card((1, 1, 1)), match, {})
    assert [c["card_id"] for c in match["candidates"]] == [2, 1]
    assert match["identity_confident"] is True
    assert match["auto_accept"] is False and match["review_reason"] == "ocr_disagrees"


def test_confirmed_ocr_card_keeps_its_auto_accept(monkeypatch):
    m, _ = _manager(monkeypatch, V.Verdict(1, 1, 0.9, 0.2, True))
    match = _match()
    m._verify_identity(_card((1, 1, 1)), match, {})
    assert match["auto_accept"] is True and match["candidates"][0]["card_id"] == 1


def test_art_only_identity_lists_the_cards_printings(monkeypatch):
    from src.services.scanner import manager as mgr

    card = types.SimpleNamespace(id=9, name="Nine", card_sets=[
        types.SimpleNamespace(set_code="NIN-EN009", set_name="Nine Set", set_rarity="Rare", image_id=9, variant_id="v9")])
    monkeypatch.setattr(mgr.ygo_service, "lookup_card_by_id_or_image", lambda cid, *a, **k: card if cid == 9 else None)
    m, _ = _manager(monkeypatch, V.Verdict(9, 9, 0.9, 0.2, True))
    match = _match()
    m._verify_identity(_card((1, 1, 1)), match, {})
    assert match["candidates"][0]["card_id"] == 9 and match["candidates"][0]["set_code"] == "NIN-EN009"
    assert match["review_reason"] == "printing_unread" and match["auto_accept"] is False


def test_lab_labels_get_numbered_names(tmp_path):
    from src.services.scanner import lab

    a = lab.save_label(b"one", 32353566, raw_dir=str(tmp_path))
    b = lab.save_label(b"two", 32353566, raw_dir=str(tmp_path))
    assert os.path.basename(a) == "32353566.jpg" and os.path.basename(b) == "32353566(1).jpg"
    assert [cid for _, cid in lab.labelled_frames(str(tmp_path))] == [32353566, 32353566]


def test_passcode_agreement_tolerates_ocr_digit_errors():
    from src.services.scanner.manager import passcode_agrees

    assert passcode_agrees(12804813, 12801833)  # two misread digits
    assert passcode_agrees(9877706, 98777036)  # a dropped digit
    assert not passcode_agrees(12345678, 87654321)
    assert not passcode_agrees(None, 12345678)


def test_narrow_art_lead_is_confident_only_when_the_passcode_agrees(monkeypatch):
    from src.services.scanner.models import OCRResult

    narrow = V.Verdict(1, 1, 0.80, 0.01, False)
    m, _ = _manager(monkeypatch, narrow)
    m.art_verifier = lambda: types.SimpleNamespace(verify=lambda w, c: narrow, min_score=V.VERIFY_MIN_SCORE)
    match = _match()
    m._verify_identity(_card((1, 1, 1)), match, {"best_ocr": OCRResult(engine="t", raw_text="", card_passcode="00000071")})
    assert match["identity_confident"] is True and match["identity"]["agreement"] == "art+passcode"

    narrow = V.Verdict(1, 1, 0.80, 0.01, False)
    m.art_verifier = lambda: types.SimpleNamespace(verify=lambda w, c: narrow, min_score=V.VERIFY_MIN_SCORE)
    match = _match()
    m._verify_identity(_card((1, 1, 1)), match, {"best_ocr": OCRResult(engine="t", raw_text="", card_passcode=None)})
    assert match["identity_confident"] is False and match["review_reason"] == "not_sure"


def test_lead_of_0_048_is_not_confident_without_passcode(tmp_path):
    """#626 R2-01: the blurry frame whose wrong top card led by 0.048 must stay "not sure"."""
    assert V.VERIFY_MIN_MARGIN == pytest.approx(0.055)
    v = V.ArtVerifier(lambda img: None, images_dir=str(tmp_path), fetch=False)
    scores = {1: 0.848, 2: 0.800}  # lead 0.048
    v._ref_path = lambda iid: f"ref-{iid}"
    v._ref_vec = lambda path: np.array([1.0, 0.0]) if path == "ref-1" else np.array([0.0, 1.0])
    q = np.array([scores[1], scores[2]])
    v._vec = lambda img: q
    verdict = v.verify(_card((1, 1, 1)), [(1, [(1, None)]), (2, [(2, None)])])
    assert verdict.card_id == 1 and round(verdict.margin, 3) == 0.048
    assert not verdict.confident


@pytest.mark.parametrize("reason,raw", [("low_confidence", 42), ("close_candidates", 98),
                                        ("fuzzy_name", 98), ("conflicting_evidence", 98)])
def test_identity_cannot_waive_printing_and_ocr_guards(monkeypatch, reason, raw):
    from src.services.scanner.models import OCRResult

    m, _ = _manager(monkeypatch, V.Verdict(1, 1, 0.96, 0.3, True))
    match = dict(_match(), auto_accept=False, ambiguity=True, review_reason=reason, rarity_auto_accept=True)
    m._verify_identity(_card((1, 1, 1)), match,
                       {"best_ocr": OCRResult(engine="t", raw_text="", set_id_conf=raw)})
    assert match["identity_confident"] and not match["auto_accept"]
    assert match["ambiguity"] and match["review_reason"] == reason


@pytest.mark.parametrize("offset", [0.5, 1, 2])
def test_translation_alone_cannot_confirm_matte_over_foil(offset):
    from src.services.scanner.manager import _align_burst_frame
    from src.services.scanner.rarity_classifier import MultiFrameRarityClassifier

    rng = np.random.default_rng(42)
    frame = cv2.resize(rng.integers(30, 200, (175, 120, 3), dtype=np.uint8), (600, 875))
    moved = cv2.warpAffine(frame, np.float32([[1, 0, offset], [0, 1, offset]]),
                           (600, 875), borderMode=cv2.BORDER_REPLICATE)
    aligned = _align_burst_frame(frame, moved)
    assert aligned is not None
    if offset == 1:
        np.testing.assert_array_equal(aligned[12:-12, 12:-12], frame[12:-12, 12:-12])
    result = MultiFrameRarityClassifier(None).classify_frames([frame, aligned], ["Common", "Ultra Rare"])
    assert not result["rarity_auto_accept"]
    assert _align_burst_frame(frame, np.flip(frame, axis=1)) is None
