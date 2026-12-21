from types import SimpleNamespace

import pytest

from src.services.scanner import catalog_print as cp
from src.services.scanner.hybrid import Catalog, Evidence

CID = 12345678
ROW = (CID, "Ultra Rare", CID, "variant")
CODE = "BOX1-EN123"


@pytest.fixture
def catalog():
    variant = SimpleNamespace(set_code=CODE, set_rarity=ROW[1], image_id=CID, variant_id=ROW[3])
    card = SimpleNamespace(id=CID, name="Sample Monster", desc="", card_sets=[variant])
    return Catalog({"en": [card]})


def words(*codes, digit="1", edition="Edition", serial="", confidence=.98):
    return ([(digit, .97)], [(edition.upper(), .96)], [(serial, .95)],
            [(c, confidence) for c in codes])


def test_agreeing_fragment_requires_unique_print_and_both_photos(catalog):
    prefix = CODE[:-1]
    pair = [words(prefix), words(prefix)]
    assert cp.resolve(catalog, CID, pair, {prefix}, {prefix})[-1] == "partial"
    assert not cp.resolve(catalog, CID, [words(), words(CODE)], set(), {CODE})
    assert not cp.resolve(catalog, CID, [words(prefix), words()], set(), set())
    catalog.codes_by_card[CID].add(prefix + "0")
    assert not cp.resolve(catalog, CID, pair, set(), set())


@pytest.mark.parametrize("alternate", [
    "BOX1-DE123", "BOX1DE123", "BOX1-EN129", "BOX1-EN22", "MVP1-ENG50",
])
def test_alternate_or_foreign_code_vetoes_print(catalog, alternate):
    assert not cp.resolve(catalog, CID, [words(CODE), words(alternate)], {CODE}, set())


@pytest.mark.parametrize("row", [
    (CID, "Secret Rare", CID, "secret"), (CID, "Ultra Rare", CID, "other"),
    (CID, "Ultra Rare", CID + 1, "other"), (CID, "New", CID, "unknown"),
    (CID + 1, "Ultra Rare", CID, "same"),
])
def test_catalog_collisions_and_unknowns(catalog, row):
    catalog.prints[CODE].add(row)
    assert not cp.resolve(catalog, CID, [words(CODE)] * 2, set(), set())


@pytest.mark.parametrize("edition", ["LIMITED EDITION", "2ND EDITION", "1. AUFLAGE"])
def test_conflicting_footer_veto(edition):
    assert not cp._first([words(), words(edition=edition)])
    assert not cp._first([words(digit=""), words(edition="")])
    assert not cp._first([words(digit=""), words()])


def test_placement_history_requires_adjacent_same_page_different_identity_and_art():
    state = SimpleNamespace()

    def observe(page, index, card, art):
        return cp._record_placement(state, dict(preview_page=page, placement_index=index), card, art)

    assert not observe("first", 1, 1, 1)
    assert not observe("second", 2, 2, 2)
    assert not observe("second", 4, 3, 3)
    assert not observe("second", 5, 3, 4)
    assert not observe("second", 6, 4, 4)
    assert observe("second", 7, 5, 5)


@pytest.mark.parametrize("scenario", [
    "positive", "weak", "foreign", "alternate", "limited", "missing_edition",
    "wrong_serial", "copy", "outside", "unexplained", "wrong_footer",
])
def test_positive_and_negative_consensus(catalog, scenario, monkeypatch, tmp_path):
    cv2 = pytest.importorskip("cv2")
    other = 87654321
    catalog.cards[other] = "Different Monster"
    exposed = scenario in {"outside", "unexplained", "wrong_footer"}
    evidence = Evidence(catalog, [["Sample Monster"], [str(other)] if exposed else []])
    evidence.add_frame([["Sample Monster"], []])
    report = {}
    if scenario == "foreign":
        report["language_analysis"] = dict(language="DE", confidence=.99)
    elif scenario == "alternate":
        report["strip_code"] = "BOX1-EN024"
    elif scenario == "limited":
        report["edition_analysis"] = dict(accepted=True, edition="Limited Edition")
    elif scenario == "copy":
        report["capture_review"] = "possible_copy"
    elif scenario == "weak":
        evidence.add_camera_pair(([["Sample Monster"], [CODE]], {CODE: .01}), None)
    evidence.fuse(report)
    (tmp_path / f"{CID}.jpg").touch()
    monkeypatch.setattr(cv2, "imread", lambda _: 1)
    monkeypatch.setattr(cp, "_aligned", lambda *_: (1, 30))
    monkeypatch.setattr(cp, "_visible", lambda *_: True)
    monkeypatch.setattr(cp, "_below_card", lambda *_: scenario != "unexplained")
    serial = str(other if scenario in ("wrong_footer", "wrong_serial") else CID)
    data = words(CODE, confidence=.01 if scenario == "weak" else .95, serial=serial,
                 digit="" if scenario == "missing_edition" else "1")
    monkeypatch.setattr(cp, "_read", lambda *_: data)
    scanner = SimpleNamespace(doctr_model=SimpleNamespace(reco_predictor=None))
    cp.verify(report, evidence, [1, 2], scanner, tmp_path)
    match = report["match_result"]
    if scenario in ("positive", "outside"):
        assert match["auto_accept"] and match["hybrid_verified"] and not match.get("hybrid")
        assert match["catalog_evidence"]["rarity_source"] == "catalog"
        assert match["candidates"][0]["variant_id"] == ROW[3]
        assert report["first_edition"]
        from src.services.scanner.manager import ScannerManager
        from src.services.scanner.models import OCRResult

        result = ScannerManager()._build_scan_result_from_match(OCRResult(engine="none", raw_text=""), match)
        assert result.first_edition and result.language == "EN"
        assert result.rarity == "Ultra Rare" and result.visual_rarity == "Unknown"
    else:
        assert not match["auto_accept"] and match["hybrid"] and not match["candidates"]


def test_catalog_prefill_only_in_editor_and_no_batch(catalog, tmp_path, monkeypatch):
    from src.services.review_queue import ReviewQueueService
    from src.services.scanner.manager import ScannerManager
    from src.ui.components import uncertainty_review as panel_module

    evidence = Evidence(catalog, [["Sample Monster"], []])
    report = {}
    evidence.fuse(report)
    cp.prefill_review(report, evidence)
    match = report["match_result"]
    assert match["hybrid"]["codes"] == [] and not match["suggestion"]["set_code"]
    assert match["hybrid"]["finish"]["catalog_prefill"]
    result = ScannerManager()._build_scan_result_from_match(None, match).model_dump()
    path = str(tmp_path / "reviews.json")
    item = ReviewQueueService(path).enqueue_scan_result(result, default_first_ed=True)
    queue = ReviewQueueService(path)
    panel = panel_module.UncertaintyReviewPanel(queue)
    monkeypatch.setattr(panel_module, "card_printings", lambda *args: [])
    panel._sync_override_from_item(queue.get_item(item.id))
    assert panel.override_set_code == CODE and panel.override_rarity == ROW[1]
    assert panel.override_variant_id == ROW[3] and panel.override_image_id == CID
    assert panel.override_language == "Unknown" and panel.override_first_ed is None
    assert not queue.batch_accept_above_threshold(0)
    with pytest.raises(ValueError):
        queue.resolve_item(item.id, manual_override=dict(card_id=CID, set_code=CODE, rarity=ROW[1]))


@pytest.mark.parametrize("reason", ["language", "code", "multiple", "projected"])
def test_prefill_suppressed_on_conflict_or_ambiguity(catalog, reason):
    evidence = Evidence(catalog, [["Sample Monster"], []])
    report = {}
    evidence.fuse(report)
    detail = report["match_result"]["hybrid"]
    if reason == "language":
        report["language_analysis"] = dict(language="DE", confidence=.99)
    elif reason == "code":
        report["strip_code"] = "BOX1-EN025"
    elif reason == "multiple":
        catalog.prints[CODE].add((CID, "Secret Rare", CID, "alternate"))
    else:
        detail["print_unresolved"] = True
    cp.prefill_review(report, evidence)
    assert "finish" not in detail


@pytest.mark.parametrize("raw, projected, language, expected", [
    ("BOX1-DE123", [("BOX1-DE123", .99)], None, "BOX1-DE123"),
    ("BOX1-DE123", [("BOX1-DE123", .99)], "EN", None),
    ("BOX1-DE123", [(CODE, .99)], None, None),
    ("DIFF-DE124", [("DIFF-DE124", .99)], None, None),
    ("B0X1-DE123", [("B0X1-DE123", .99)], None, None),
    (CODE, [(CODE, .99), ("BOX1DE123", .99)], None, None),
    ("BOX1-ENI23", [(CODE, .98)], None, CODE),
    ("BOX1-ENI23", [("BOX1-ENI23", .98)], None, None),
    (None, [(CODE, .98)], "DE", None),
    (None, [(CODE, .50)], None, None),
    (None, [(CODE, .98)], None, CODE),
])
def test_review_only_projection(catalog, tmp_path, monkeypatch, raw, projected, language, expected):
    np = pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    from src.services.scanner import finish_evidence

    catalog.prints["DIFF-EN124"].add((222, "Rare", 222, "other"))
    evidence = Evidence(catalog, [["Sample Monster"], [raw] if raw else []])
    evidence.print_supported = False
    report = {}
    if language:
        report["language_analysis"] = dict(language=language, confidence=.99)
    evidence.fuse(report)
    (tmp_path / f"{CID}.jpg").touch()
    image = np.zeros((60, 40, 3), np.uint8)
    monkeypatch.setattr(finish_evidence, "_align", lambda *_: image)
    monkeypatch.setattr(cp, "_read", lambda *_: ([], [], [], projected))
    scanner = SimpleNamespace(doctr_model=SimpleNamespace(reco_predictor=None))
    cp.read_single(report, evidence, image, scanner, tmp_path)
    cp.prefill_review(report, evidence)
    match = report["match_result"]
    assert match["suggestion"]["set_code"] == expected
    assert match["hybrid"] and not match["candidates"] and not match["auto_accept"]
    if expected is None and raw is None and language is None:
        # The unique local printing is an editable default, never an OCR read.
        assert "Code not read" in match["hybrid"]["finish"]["signals"][0]
    elif expected != CODE:
        assert not match["hybrid"].get("finish")


def test_localized_lookup_requires_unique_artwork(catalog, tmp_path, monkeypatch):
    pytest.importorskip("cv2")
    from src.services.scanner import camera_read, finish_evidence

    (tmp_path / f"{CID}.jpg").touch()
    monkeypatch.setattr(finish_evidence, "_align", lambda *_: None)
    lookup = camera_read.identity_from_strip
    assert lookup(None, catalog, "BOX1-DE123", tmp_path) is None
    monkeypatch.setattr(finish_evidence, "_align", lambda *_: object())
    assert lookup(None, catalog, "BOX1-DE123", tmp_path) == CID
    assert lookup(None, catalog, "BOX1-DEI23", tmp_path) == CID
    assert lookup(None, catalog, CODE, tmp_path) is None
    catalog.prints["B0X1-EN123"].add((222, "Rare", 222, "other"))
    assert lookup(None, catalog, "BOX1-DE123", tmp_path) is None


def test_partial_heading_needs_geometric_confirmation(catalog, tmp_path, monkeypatch):
    np = pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    from src.services.scanner import camera_read, finish_evidence

    image = np.zeros((640, 480, 3), np.uint8)
    (tmp_path / f"{CID}.jpg").touch()
    scanner = SimpleNamespace(_run_ocr_on_crop=lambda *_: ([], [], SimpleNamespace(pages=[])))
    monkeypatch.setattr(finish_evidence, "_align", lambda *_: None)
    assert camera_read.recover_heading(scanner, image, catalog, "monster", tmp_path) is None
    monkeypatch.setattr(finish_evidence, "_align", lambda *_: image)
    assert camera_read.recover_heading(scanner, image, catalog, "monster", tmp_path) == CID
    assert camera_read.recover_heading(scanner, image, catalog, "unrelated", tmp_path) is None


@pytest.mark.parametrize("obstruction", ["", "art", "code", "title", "edition", "serial"])
def test_warp_visibility_blocks_extrapolated_evidence(obstruction):
    np = pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    card = np.full((1660, 1000, 4), 255, np.uint8)
    card[:35, :35] = 0  # Cosmetic corner outside the evidence regions.
    if obstruction:
        left, top, _, _ = cp._REGIONS[obstruction]
        card[top, left + 10, 3] = 254
    assert {r for r in cp._REGIONS if not cp._visible(card, r)} == ({obstruction} if obstruction else set())
    digit, edition, serial, code = cp._read(card, lambda patches: [("VISIBLE", .99)] * len(patches))
    assert bool(digit) == bool(edition) == (obstruction != "edition")
    assert bool(serial) == (obstruction not in ("edition", "serial"))
    assert bool(code) == (obstruction != "code")


def test_sift_permits_cosmetic_clip_but_requires_art():
    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    reference = np.random.default_rng(42).integers(0, 256, (583, 400, 3), dtype=np.uint8)
    frame = cv2.copyMakeBorder(reference, 20, 477, 20, 0, cv2.BORDER_CONSTANT)
    card, inliers = cp._aligned(frame[:, :-8], reference)
    assert inliers >= 10 and all(cp._visible(card, key) for key in cp._REGIONS)
    card, _ = cp._aligned(frame[:, :-54], reference)
    assert not cp._visible(card, "code")
    assert cp._aligned(frame[:, :-120], reference) is None


@pytest.mark.parametrize("case", [
    "read", "multi", "catalogued", "different_prefix", "foreign", "language",
    "wrong_owner", "different_digits", "classic_conflict", "prior_only", "unread", "title_conflict",
])
def test_numeric_zero_requires_exact_current_read_and_never_automates(catalog, case):
    code = "BOX1-EN023"
    alias = {"different_prefix": "BOXL-ENO23", "foreign": "BOX1-DEO23",
             "different_digits": "BOX1-ENO24"}.get(case, "BOX1-ENO23")
    catalog.prints[code].add(ROW)
    catalog.codes_by_card[CID].add(code)
    if case == "catalogued":
        catalog.prints[alias].add(ROW)
    if case == "multi":
        catalog.prints[code].add((CID, "Rare", CID, "alternate"))
    if case == "wrong_owner":
        catalog.cards[999] = "Other Card"
        catalog.prints[code].add((999, "Rare", CID, "collision"))
    codes = [alias] if case in ("prior_only", "unread") else [code, alias]
    evidence = Evidence(catalog, [["Sample Monster"], codes])
    evidence.add_frame([["Sample Monster"], [code] if case == "prior_only" else [alias]])
    report = {"capture_review": "possible_copy"}
    if case == "language":
        report["language_analysis"] = {"language": "DE", "confidence": .99}
    if case == "classic_conflict":
        report["strip_code"] = "BOX1-EN999"
    if case == "title_conflict":
        report["match_result"] = {"title_review": {"card_id": 999}}
    evidence.fuse(report)
    cp.verify(report, evidence, [], None, "")
    match = report["match_result"]
    assert not match["auto_accept"] and not match["candidates"]
    assert match["suggestion"]["set_code"] == (code if case in ("read", "multi") else None)
    if case == "multi":
        assert len(match["hybrid"]["finish"]["printings"]) == 2


@pytest.mark.parametrize("heading,score,accepted", [
    ("", .01, False), ("", .7, False), ("", .95, True),
    ("Sample Monster", .01, False), ("Sample Monster", .65, True),
])
def test_conflicting_letter_does_not_inflate_exact_digit_score(catalog, heading, score, accepted):
    code, alias = "BOX1-EN023", "BOX1-ENO23"
    catalog.prints[code].add(ROW)
    evidence = Evidence(catalog, [[heading], [alias]])
    evidence.add_camera_pair(([[heading], [code, alias]], {code: score, alias: .99}), None)
    report = {}
    evidence.fuse(report)
    match = report["match_result"]
    assert bool(match["suggestion"]["set_code"]) == accepted
    assert not match["auto_accept"]


@pytest.mark.parametrize("score,requires_art", [(.95, False), (.65, True), (.8, True)])
def test_agreeing_code_without_title_stays_manual(catalog, score, requires_art, monkeypatch, tmp_path):
    cv2 = pytest.importorskip("cv2")
    evidence = Evidence(catalog, [[], []])
    evidence.add_camera_pair(([[""], [CODE]], {CODE: score}), None if score == .8 else ([[""], [CODE]], {CODE: .93}))
    report = {}
    evidence.fuse(report)
    match = report["match_result"]
    assert bool(match["suggestion"]["set_code"]) != requires_art
    (tmp_path / f"{CID}.jpg").touch()
    monkeypatch.setattr(cv2, "imread", lambda _: 1)
    monkeypatch.setattr(cp, "_aligned", lambda *_: (1, 25))
    monkeypatch.setattr(cp, "_visible", lambda *_: True)
    monkeypatch.setattr(cp, "_read", lambda *_: words(CODE))
    scanner = SimpleNamespace(doctr_model=SimpleNamespace(reco_predictor=None))
    cp.verify(report, evidence, [1, 2], scanner, tmp_path)
    assert match["suggestion"]["set_code"] == CODE
    assert match is report["match_result"] and not match["auto_accept"]


@pytest.mark.parametrize("competing", ["", "BOX1-DE023", "BOX2-EN023", "BOX1-EN024", "BOX1-ENO24"])
def test_projected_multi_rarity_requires_exact_code_and_no_competitors(catalog, competing):
    code = "BOX1-EN023"
    alias = "BOX1-ENO23"
    catalog.prints[code].update([ROW, (CID, "Rare", CID, "alternate")])
    catalog.codes_by_card[CID].add(code)
    evidence = Evidence(catalog, [["Sample Monster"], [alias]])
    report = {}
    evidence.fuse(report)
    readings = [words(code), words(alias, competing)]
    cp._projected_review(report, evidence, readings, None, "")
    match = report["match_result"]
    assert match["suggestion"]["set_code"] == (None if competing else code)
    assert not match["auto_accept"]
    if not competing:
        assert len(match["hybrid"]["finish"]["printings"]) == 2


@pytest.mark.parametrize("prior,score,expected", [
    ("BAX1-EN023", .43, True), ("BAX1-EN023", .45, False), ("BAX1-EN024", .4, False),
    ("BAX1-DE023", .4, False), ("SET2-EN023", .4, False),
])
def test_unlisted_prior_family_never_overrides_real_competitor(catalog, prior, score, expected):
    code, alias = "BOX1-EN023", "BOX1-ENO23"
    catalog.prints[code].add(ROW)
    catalog.families.add("SET2")
    evidence = Evidence(catalog, [["Sample Monster"], [code]])
    evidence.add_camera_pair(([[""], [alias]], {alias: .83}), ([["Sample Monster"], [prior]], {prior: score}))
    report = {}
    evidence.fuse(report)
    match = report["match_result"]
    assert bool(match["suggestion"]["set_code"]) == expected
    assert prior in evidence._prior_codes and evidence.print_conflict
    assert not match["auto_accept"]


@pytest.mark.parametrize("case", [
    "adjacent", "same", "gap", "other_page", "weak_serial", "weak_prior",
    "alternate", "listed_alias", "louder_alias", "native_alias", "wrong_language", "two_rarities", "punctuated_foreign", "punctuated_number",
])
def test_paired_literal_after_verified_placement(case, catalog, tmp_path, monkeypatch):
    cv2 = pytest.importorskip("cv2")
    code = "BOX1-EN023"
    alias = "BOX1-ENO23"
    catalog.codes_by_card[CID].add(code)
    catalog.prints[code].add(ROW)
    if case == "listed_alias":
        catalog.prints[alias].add(ROW)
    if case == "two_rarities":
        catalog.prints[code].add((CID, "Secret Rare", CID, "other"))
    evidence = Evidence(catalog, [[], [code]])
    evidence.signals["similar title"] = {CID}
    report = {"capture_review": "possible_copy"}
    evidence.fuse(report)
    if case == "native_alias":
        evidence._prior_codes.add(alias)
    primary = words(code, serial=str(CID))
    if case == "weak_serial":
        primary[2][:] = [(str(CID), .8)]
    prior = words(code, confidence=.6 if case == "weak_prior" else .85)
    prior[3].append((alias, .9 if case == "louder_alias" else .7))
    if case == "alternate":
        prior[3].append((CODE, .8))
    if case == "wrong_language":
        prior[3].append(("BOX1-DE023", .8))
    if case == "punctuated_foreign":
        prior[3].append(("BOX1- DE023:", .98))
    if case == "punctuated_number":
        prior[3].append(("BOX1-EN024.", .98))
    sequence = iter((primary, prior))
    (tmp_path / f"{CID}.jpg").touch()
    monkeypatch.setattr(cv2, "imread", lambda _: 1)
    monkeypatch.setattr(cp, "_aligned", lambda *_: (1, 50))
    monkeypatch.setattr(cp, "_visible", lambda *_: True)
    monkeypatch.setattr(cp, "_read", lambda *_: next(sequence))
    scanner = SimpleNamespace(doctr_model=SimpleNamespace(reco_predictor=None))
    old = CID if case == "same" else 98765432
    state = SimpleNamespace(verified_placement=("page", 1, old, old))
    options = dict(gate_reason="possible_copy", preview_page="else" if case == "other_page" else "page",
                   placement_index=3 if case == "gap" else 2)
    cp.verify(report, evidence, [1, 2], scanner, tmp_path, options=options, state=state)
    assert report["match_result"]["auto_accept"] == (case == "adjacent")
    if case == "adjacent":
        assert report["distinct_placement"]
        assert report["match_result"]["candidates"][0]["set_code"] == code


@pytest.mark.parametrize("case", ["ok", "foreign", "listed", "missing", "weak", "occluded"])
def test_print_only_ambiguity_can_anchor_next_placement_but_never_write(case, catalog, tmp_path, monkeypatch):
    cv2 = pytest.importorskip("cv2")
    code = "BOX1-EN023"
    alias = "BOX1-DE023" if case == "foreign" else "BOX1-ENO23"
    catalog.codes_by_card[CID].add(code)
    catalog.prints[code].add(ROW)
    if case == "listed":
        catalog.prints[alias].add(ROW)
    evidence = Evidence(catalog, [["Sample Monster"], [code, alias]])
    report = {}
    evidence.fuse(report)
    (tmp_path / f"{CID}.jpg").touch()
    monkeypatch.setattr(cv2, "imread", lambda _: 1)
    monkeypatch.setattr(cp, "_aligned", lambda *_: (1, 15 if case == "weak" else 60))
    monkeypatch.setattr(cp, "_visible", lambda *_: case != "occluded")
    monkeypatch.setattr(cp, "_read", lambda *_: words("" if case == "missing" else code))
    scanner = SimpleNamespace(doctr_model=SimpleNamespace(reco_predictor=None))
    state = SimpleNamespace(verified_placement=None)
    cp.verify(report, evidence, [1, 2], scanner, tmp_path, state=state,
              options=dict(preview_page="page", placement_index=1))
    assert not report["match_result"]["auto_accept"]
    assert bool(state.verified_placement) == (case == "ok")


@pytest.mark.parametrize("case", [
    "ok", "missing_serial", "weak", "no_title", "no_effect", "no_edition", "competing",
    "foreign", "bad_number", "absent_native", "no_literal", "printed_conflict", "prior_native_conflict", "foreign_punctuation", "punctuation_only",
])
def test_literal_prior_print_corroborated_by_two_independent_readers(case, catalog, monkeypatch):
    from src.services.scanner import line_review

    code = "BOX1-EN050"
    fragment = "BOX1-ENOSO"
    catalog.codes_by_card[CID].add(code)
    catalog.prints[code].add(ROW)
    evidence = Evidence(catalog, [["Sample Monster"], []])
    if case != "no_effect":
        evidence.signals["stats + effect"] = {CID}
    if case == "no_title":
        evidence.headings.clear()
    if case == "competing":
        catalog.prints[fragment].add(ROW)
    if case == "printed_conflict":
        evidence.codes.add(CODE)
    primary = words(fragment, serial="" if case == "missing_serial" else str(CID))
    prior = words(fragment, digit="" if case == "no_edition" else "1")
    if case != "no_literal":
        prior[3].append((code, .5 if case == "weak" else .7))
    if case == "foreign_punctuation":
        prior[3].append(("BOX1-DE050:", .95))
    if case == "punctuation_only":
        prior[3][-1] = (code + ".", .95)
    if case == "foreign":
        prior[3].append(("BOX1-DE050", .9))
    if case == "bad_number":
        primary[3].append(("BOX1-EN051", .8))

    def native(frame, reader, proof):
        word = fragment if frame == 1 else code
        if case != "absent_native":
            proof.append((word, None))
        if case == "prior_native_conflict" and frame == 2:
            proof.append((CODE, None))
        return {word: None}

    monkeypatch.setattr(line_review, "_tokens", native)
    scanner = SimpleNamespace(doctr_model=SimpleNamespace(reco_predictor=None))
    result = cp._prior_print([1, 2], scanner, evidence, [primary, prior], CID)
    assert result == ((code, .7) if case == "ok" else None)


@pytest.mark.parametrize("scenario", [
    "edition_only", "first", "limited", "missing", "other_serial", "foreign", "bad_marker",
    "wrong_variant", "partial", "weak", "not_ranked", "copy", "clip", "weak_alignment",
    "pair", "conflicting_pair", "effect_limit", "wrong_footer", "other_finish",
])
def test_ranked_foreground_verification(catalog, scenario, monkeypatch, tmp_path):
    cv2 = pytest.importorskip("cv2")
    footer = {
        "first": "1st Edition", "limited": "Limited Edition", "missing": "",
        "wrong_footer": "2nd Edition",
    }.get(scenario, "Edition")
    zones = [["Sample Monster", f"{CID} {footer}"], [CODE]]
    if scenario == "effect_limit":
        zones[0].append("Limit the number of cards")
    evidence = Evidence(catalog, zones)
    frames = [1]
    if scenario in ("pair", "conflicting_pair"):
        evidence.add_frame(zones)
        frames.append(2)
    if scenario == "other_finish":
        catalog.prints[CODE].add((CID, "Secret Rare", CID, "alternate"))
    report = {}
    evidence.fuse(report)
    detail = report["match_result"]["hybrid"]
    if scenario == "not_ranked":
        detail["ranked_print_auto"] = False
    if scenario == "copy":
        report["capture_review"] = "possible_copy"
    (tmp_path / f"{CID}.jpg").touch()
    monkeypatch.setattr(cv2, "imread", lambda _: 1)
    monkeypatch.setattr(cp, "_aligned", lambda f, _: (f, 20 if scenario == "weak_alignment" else 60))
    monkeypatch.setattr(cp, "_visible", lambda *_: scenario != "clip")

    def read(frame, *_args, **_kwargs):
        codes = [CODE]
        if scenario == "conflicting_pair" and frame == 2:
            codes = ["BOX1-EN124"]
        if scenario == "partial":
            codes = [CODE[:-1]]
        if scenario == "foreign":
            codes.append("BOX1-DE123:")
        if scenario == "wrong_variant":
            codes.append("BOX1-EN124")
        return words(*codes, digit="", serial=str(CID + (scenario == "other_serial")),
                     edition="LIMITED EDITION" if scenario == "bad_marker" else "EDITION",
                     confidence=.4 if scenario == "weak" else .99)

    monkeypatch.setattr(cp, "_read", read)
    scanner = SimpleNamespace(get_doctr=lambda **_: None, doctr_model=SimpleNamespace(reco_predictor=None))
    cp.verify_ranked(report, evidence, frames, zones, scanner, tmp_path)
    result = report["match_result"]
    expected = scenario in ("edition_only", "first", "pair", "effect_limit")
    assert result["auto_accept"] is expected
    if expected:
        assert result["frame_count"] == len(frames)
        assert result["edition"] == "1st Edition"
        assert result["candidates"][0]["variant_id"] == ROW[3]


def test_prior_edition_conflict_detects_split_label_without_blocking_effect_text():
    primary = [["Limit the number of cards", "12345678 Edition"], []]
    assert not cp.edition_conflict(primary, None)
    assert cp.edition_conflict(primary, [["12345678 Limited", "Edition"], []])
    assert cp.edition_conflict(primary, [[], ["2nd Edition"]])


@pytest.mark.parametrize("text,expected", [
    ("Edition", True), ("1st Edition", True), ("1. Auflage", True),
    ("LIMITED EDITION", False), ("", False), ("2nd Edition", False),
])
def test_review_edition_requires_matching_footer(catalog, text, expected):
    zones = [["Sample Monster", f"{CID} {text}"], []]
    evidence = Evidence(catalog, zones)
    assert bool(cp.review_edition(evidence, zones, None, CID)) == expected
    assert cp.review_edition(evidence, zones, None, CID + 1) is None
    assert cp.review_edition(evidence, zones, [["LIMITED", "Edition"], []], CID) is None


@pytest.mark.parametrize("case", ["match", "listed", "wrong_digit", "language", "weak", "serial",
                                  "edition", "other_print", "prefix", "no_alias_permission"])
def test_ranked_zero_requires_unique_physical_suffix(catalog, case):
    code, alias = "BOX1-EN057", "BOX1-ENO57"
    catalog.prints[code].add(ROW)
    if case == "listed":
        catalog.prints[alias].add((CID + 1, "Rare", CID + 1, "other"))
    label = {"wrong_digit": "BOX1-ENO58", "language": "BOX1-DEO57",
             "prefix": "B0X1-ENO57"}.get(case, alias)
    reading = words(label, serial=str(CID + (case == "serial")),
                    edition="Limited Edition" if case == "edition" else "Edition",
                    confidence=.4 if case == "weak" else .83)
    reading[3].append((code, .59))
    if case == "other_print":
        reading[3].append((CODE, .97))
    result = cp._aligned_scores(reading, catalog, CID, code, case != "no_alias_permission")
    assert bool(result) == (case == "match")


def test_short_top_border_noise_falls_back_to_second_line_title(catalog):
    for noise in ("Rr", "DED RE"):
        ev = Evidence(catalog, [[noise, "Sample Monster"], []])
        assert ev.headings == {CID}
        assert ev.signals["title"] == {CID}
    # A full-length non-matching first line is not overridden by line 2.
    ev = Evidence(catalog, [["Some Long Unrelated Heading", "Sample Monster"], []])
    assert ev.headings == set()


def test_weaker_unlisted_doctr_lookalike_does_not_veto_exact_read(catalog):
    code = "PGL2-EN084"
    catalog.codes_by_card[CID].add(code)
    catalog.prints[code].add((CID, "Gold Rare", CID, "gold"))
    primary = words(code, confidence=.75)
    primary[3].extend([("PGL2-ENO84", .60), ("PGL2-EN084:", .62), ("EPGL2-EN084", .50)])
    prior = words(code, confidence=.84)
    prior[3].append(("PGL2-EN0845", .46))
    resolved = cp.resolve(catalog, CID, [primary, prior], set(), set())
    assert resolved and resolved[0] == code and resolved[1] == "Gold Rare"
    # Foreign language code still vetoes even at lower score.
    prior[3].append(("PGL2-DE084", .50))
    assert cp.resolve(catalog, CID, [primary, prior], set(), set()) is None


def test_prior_frame_literal_with_primary_lookalike_resolves(catalog):
    code = "MAMO-EN022"
    catalog.codes_by_card[CID].add(code)
    catalog.prints[code].add((CID, "Ultra Rare", CID, "ultra"))
    primary = words("MAMO-ENO22", confidence=.78)
    prior = words(code, confidence=.85)
    resolved = cp.resolve(catalog, CID, [primary, prior], set(), set())
    assert resolved and resolved[0] == code


def test_first_edition_allows_corroborated_prior_digit():
    primary = ([("1", .59)], [("EDITION", 1.0)], [], [])
    prior = ([("1", .90)], [("EDITION", 1.0)], [], [])
    assert cp._first([primary, prior])
    # Without a primary digit or with a conflicting footer, still rejected.
    assert not cp._first([([], [("EDITION", 1.0)], [], []), prior])
    assert not cp._first([primary, ([("1", .90)], [("LIMITED EDITION", .95)], [], [])])


@pytest.mark.parametrize("case", ["unique", "image_mismatch", "close_margin", "missing_ref"])
def test_multi_artwork_card_aligns_unique_winner(case, catalog, tmp_path, monkeypatch):
    from pathlib import Path

    cv2 = pytest.importorskip("cv2")
    alt_code = "ALT1-EN001"
    catalog.codes_by_card[CID].add(alt_code)
    catalog.prints[alt_code].add((CID, "Secret Rare", CID + 1, "alt"))
    (tmp_path / f"{CID}.jpg").touch()
    if case != "missing_ref":
        (tmp_path / f"{CID + 1}.jpg").touch()
    evidence = Evidence(catalog, [["Sample Monster"], [CODE]])
    evidence.add_frame([["Sample Monster"], [CODE]])
    report = {}
    evidence.fuse(report)
    monkeypatch.setattr(cv2, "imread", lambda p: int(Path(p).stem))
    if case == "image_mismatch":
        monkeypatch.setattr(cp, "_aligned", lambda frame, ref: (1, 20) if ref == CID else (1, 80))
    elif case == "close_margin":
        monkeypatch.setattr(cp, "_aligned", lambda frame, ref: (1, 50) if ref == CID else (1, 40))
    else:
        monkeypatch.setattr(cp, "_aligned", lambda frame, ref: (1, 80) if ref == CID else (1, 20))
    monkeypatch.setattr(cp, "_visible", lambda *_: True)
    monkeypatch.setattr(cp, "_read", lambda *_: words(CODE))
    scanner = SimpleNamespace(doctr_model=SimpleNamespace(reco_predictor=None))
    cp.verify(report, evidence, [1, 2], scanner, tmp_path)
    assert report["match_result"]["auto_accept"] is (case == "unique")
    if case == "unique":
        assert report["match_result"]["candidates"][0]["set_code"] == CODE


def test_corroborated_identity_anchors_placement_chain_when_alignment_fails(catalog, tmp_path, monkeypatch):
    cv2 = pytest.importorskip("cv2")
    (tmp_path / f"{CID}.jpg").touch()
    evidence = Evidence(catalog, [["Sample Monster", str(CID)], []])
    evidence.add_frame([["Sample Monster", str(CID)], []])
    report = {}
    evidence.fuse(report)
    monkeypatch.setattr(cv2, "imread", lambda _: 1)
    monkeypatch.setattr(cp, "_aligned", lambda *_: None)
    state = SimpleNamespace()
    opts = dict(gate_reason="new_card", preview_page="page", placement_index=1)
    cp.verify(report, evidence, [1, 2], None, tmp_path, options=opts, state=state)
    assert report["match_result"]["auto_accept"] is False
    assert state.verified_placement == ("page", 1, CID, CID)


def test_single_print_card_lookalike_strip_resolves_only_when_unique_and_en(catalog):
    only_code = "CORI-EN100"
    catalog.codes_by_card[CID] = {only_code}
    catalog.prints[only_code].add((CID, "Super Rare", CID, "super"))
    primary = words("CORI-ENIOO", confidence=.70)
    prior = words("CORFENTOO", confidence=.58)
    resolved = cp.resolve(catalog, CID, [primary, prior], set(), set())
    assert resolved and resolved[0] == only_code and resolved[4] == "single_print_strip"
    # Foreign strip or second catalog printing must reject.
    assert cp.resolve(catalog, CID, [words("CORI-DE100", confidence=.90), prior], set(), set()) is None
    catalog.codes_by_card[CID].add("CORI-EN101")
    assert cp.resolve(catalog, CID, [primary, prior], set(), set()) is None


def test_edition_keyword_resolves_first_edition_and_limited_sets():
    # Non-Limited set: strong EDITION on both frames with non-empty blurred digit resolves 1st Edition.
    r0 = ([("P", .85)], [("PEDITION", .98)], [], [])
    r1 = ([("P", .80)], [("EDITION", .99)], [], [])
    assert cp._resolve_edition([r0, r1], "PGL2-EN084")[0] == "1st Edition"
    # Empty digit crop still rejected.
    assert cp._resolve_edition([([], [("EDITION", .99)], [], []), r1], "PGL2-EN084") is None
    # LIMITED EDITION on a non-Limited set still rejected.
    assert cp._resolve_edition([r0, ([], [("LIMITED EDITION", .95)], [], [])], "PGL2-EN084") is None
    # Limited-Edition-only set resolves Limited Edition.
    assert cp.is_limited_edition_code("CT13-EN012")
    assert cp.is_limited_edition_code("TLM-ENSE2")
    assert not cp.is_limited_edition_code("MAMO-EN050")
    lim_r0 = ([], [("LIMITED EDITION", .95)], [], [])
    assert cp._resolve_edition([lim_r0, lim_r0], "CT13-EN012")[0] == "Limited Edition"


def test_unambiguous_set_prefix_resolves_when_trailing_digits_unreadable(catalog):
    catalog.codes_by_card[CID] = {"LED9-EN020", "MAMO-EN095"}
    catalog.prints["MAMO-EN095"].add((CID, "Ultra Rare", CID, "mamo"))
    r0 = words("MAMO-EN???", confidence=.85)
    r1 = words("MAMO-EN", confidence=.75)
    resolved = cp.resolve(catalog, CID, [r0, r1], set(), set())
    assert resolved and resolved[0] == "MAMO-EN095" and resolved[4] == "prefix"
    # Second printing in the same set makes prefix ambiguous -> must reject.
    catalog.codes_by_card[CID].add("MAMO-EN096")
    assert cp.resolve(catalog, CID, [r0, r1], set(), set()) is None


def test_glare_fallback_auto_accepts_when_title_code_and_edition_are_clear(catalog, tmp_path, monkeypatch):
    cv2 = pytest.importorskip("cv2")
    (tmp_path / f"{CID}.jpg").touch()
    evidence = Evidence(catalog, [["Sample Monster"], [CODE]])
    evidence.add_frame([["Sample Monster"], [CODE]])
    report = {"edition_analysis": {"accepted": True, "edition": "1st Edition", "confidence": .95}}
    evidence.fuse(report)
    monkeypatch.setattr(cv2, "imread", lambda _: 1)
    monkeypatch.setattr(cp, "_aligned", lambda *_: None)
    opts = dict(gate_reason="new_card", preview_page="page", placement_index=1)
    cp.verify(report, evidence, [1, 2], None, tmp_path, options=opts, state=SimpleNamespace())
    assert report["match_result"]["auto_accept"] is True
    assert report["match_result"]["candidates"][0]["set_code"] == CODE
    assert report["match_result"]["catalog_evidence"]["code_source"] == "glare_fallback"


def test_confident_visual_rarity_resolves_multi_rarity_code(catalog, tmp_path, monkeypatch):
    cv2 = pytest.importorskip("cv2")
    catalog.prints[CODE].add((CID, "Secret Rare", CID, "secret"))
    (tmp_path / f"{CID}.jpg").touch()
    evidence = Evidence(catalog, [["Sample Monster"], [CODE]])
    evidence.add_frame([["Sample Monster"], [CODE]])
    report = {"rarity_analysis": {"visual_tier": "Secret Rare", "rarity_auto_accept": True,
                                  "ambiguity": False, "rarity_confidence": .95}}
    evidence.fuse(report)
    monkeypatch.setattr(cv2, "imread", lambda _: 1)
    monkeypatch.setattr(cp, "_aligned", lambda *_: (1, 50))
    monkeypatch.setattr(cp, "_visible", lambda *_: True)
    monkeypatch.setattr(cp, "_read", lambda *_: words(CODE))
    scanner = SimpleNamespace(doctr_model=SimpleNamespace(reco_predictor=None))
    cp.verify(report, evidence, [1, 2], scanner, tmp_path)
    assert report["match_result"]["auto_accept"] is True
    assert report["match_result"]["candidates"][0]["rarity"] == "Secret Rare"
