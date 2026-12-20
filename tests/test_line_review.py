"""Camera print-line review must not turn a fuzzy token into verified evidence."""
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from src.services.scanner import hybrid, line_review as lines

NUM = 12345678
KEY = "TEST-EN042"


@pytest.fixture
def catalog():
    def card(cid, name, code):
        row = NS(set_code=code, set_rarity="Rare", image_id=cid, variant_id="v")
        return NS(id=cid, name=name, desc="", card_sets=[row])
    return hybrid.Catalog({"en": [card(NUM, "Silver Dragon", KEY), card(234, "Lower Knight", "SET-EN123")]})


@pytest.mark.parametrize("case", [
    "exact", "partial", "conflict", "foreign", "prior", "alternate", "mixed", "unknown", "competing",
    "prior_only", "ambiguous", "unresolved", "model", "auto", "missing_art", "stack",
])
def test_review_only_candidate(monkeypatch, catalog, case):
    evidence = hybrid.Evidence(catalog, [["Silver Dragon"], []])
    report = {}
    evidence.fuse(report)
    current = {KEY: .95}
    previous = {KEY: .94}
    if case in {"partial", "mixed", "ambiguous"}:
        current = {"TEST-EN04": .91}
    if case == "mixed":
        current["TEST-EN99"] = .9
    if case == "ambiguous":
        catalog.codes_by_card[NUM].add("TEST-EN043")
    if case == "prior_only":
        current = {}
    if case == "unresolved":
        report["match_result"]["hybrid"]["print_unresolved"] = True
    if case == "prior":
        evidence._prior_codes.add("TEST-DE042")
    if case == "alternate":
        current["TEST-EN041"] = .92
    if case == "model":
        evidence.model = "conflict"
    if case == "conflict":
        report["strip_code"] = "SET-EN123"
    if case == "foreign":
        current["TEST-FR042"] = .94
    if case == "competing":
        evidence.signals["title"].add(234)
    if case == "unknown":
        current = {"TEST-EN999": .96}
        evidence.codes = set(current)
    if case == "auto":
        report["match_result"]["auto_accept"] = True
    if case in {"stack", "missing_art"}:
        current = {"SET-EN123": .98}
    monkeypatch.setattr(lines, "_tokens", Mock(side_effect=[current, previous]))
    monkeypatch.setattr(lines, "aligned_headings", lambda *args: set() if case == "missing_art" else args[-1])
    frame = NS(shape=(1920, 1080))
    lines.review(report, evidence, frame, frame, NS(doctr_model=NS(reco_predictor=None)), ".")
    result = report["match_result"]
    assert result["suggestion"]["card_id"] == NUM
    assert result["auto_accept"] == (case == "auto")
    assert result["suggestion"]["set_code"] == (KEY if case in {"exact", "partial"} else None)
    if case == "partial":
        assert result["hybrid"]["catalog_source"] == "partial"
        assert result["hybrid"]["codes"] == ["TEST-EN04"]


@pytest.mark.parametrize("case", ["ok", "missing_serial", "different_serial", "weak", "no_exact", "one_native",
                                  "no_doctr", "unbound", "multiple_sets", "wrong_family", "bad_number", "legacy", "modern", "prior"])
def test_secondary_print_requires_exact_native_and_two_serials(monkeypatch, catalog, case):
    evidence = hybrid.Evidence(catalog, [["Silver Dragon", str(NUM)], []])
    primary = ([], [], [(str(NUM), .99)], [(KEY, .96)])
    if case == "unbound":
        primary[3].clear()
    if case == "multiple_sets":
        catalog.codes_by_card[NUM].add("BOX-EN040")
    previous = ([], [], [(str(NUM), .98)], [])
    proof = [(KEY, None), (KEY, None), (KEY, .96)]
    if case == "missing_serial":
        previous[2].clear()
    if case == "different_serial":
        previous[2][:] = [("99999999", .99)]
    if case == "one_native":
        del proof[0]
    if case == "no_exact":
        proof[:2] = [("TEST-ENO42", None)] * 2
    if case == "no_doctr":
        proof.pop()
    if case == "weak":
        proof[-1] = (KEY, .4)
    if case == "prior":
        evidence._prior_codes.add("SET-EN123")
    for flag, word in (("bad_number", "TEST-ENO43"), ("legacy", "TESTG042"),
                       ("modern", "TEST-DE04"), ("wrong_family", "DEMO-EN043")):
        if case == flag:
            previous[3].append((word, .9))

    def tokens(frame, recognize, observations):
        observations.extend(proof)
        return {KEY: .96}

    monkeypatch.setattr(lines, "_tokens", tokens)
    scanner = NS(doctr_model=NS(reco_predictor=None))
    result = lines.corroborated_line(None, scanner, evidence, (primary, previous), NUM)
    assert result == ((KEY, .96) if case == "ok" else None)


def test_tilted_border_and_blank_frame():
    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    image = np.zeros((1920, 1080, 3), np.uint8)
    assert not list(lines._strips(image))
    cv2.line(image, (120, 1400), (985, 1250), (240, 240, 240), 3)
    strip, = lines._strips(image)
    assert strip.shape == (160, 280, 3)
    assert np.ptp(np.argwhere(strip[:, :220, 0] > 170)[:, 0]) < 8


@pytest.mark.parametrize("case", ["ok", "other_art", "region", "number", "weak", "no_family", "no_exact", "numeric_alias",
                                  "incompatible_prefix", "letter_digits"])
def test_prior_complements_exact_primary_read_for_review_only(monkeypatch, catalog, case):
    evidence = hybrid.Evidence(catalog, [["Silver Dragon"], []])
    report = {}
    evidence.fuse(report)
    if case != "no_exact":
        evidence.codes = {KEY}
    frame, prior = NS(shape=(1920, 1080)), object()
    current = {"OTHER-ENO4G" if case == "no_family" else "TEST-ENO4G": .8}
    previous = {"TEST-ENO42": .5 if case == "weak" else None}
    if case == "region":
        previous["TEST-DE042"] = .9
    if case == "incompatible_prefix":
        current = {"TEST-EN79": .94}
    if case == "letter_digits":
        current = {"TEST-ENI23": .98}
    if case == "numeric_alias":
        previous["TEST-ENO43"] = .9
    if case == "number":
        current["TEST-EN043"] = .89
    monkeypatch.setattr(lines, "_tokens", Mock(side_effect=[current, previous]))
    monkeypatch.setattr(lines, "aligned_headings",
                        lambda x, *_: set() if case == "other_art" and x is prior else {NUM})
    lines.review(report, evidence, frame, prior, NS(doctr_model=NS(reco_predictor=None)), ".")
    result = report["match_result"]
    assert result["suggestion"]["set_code"] == (KEY if case == "ok" else None)
    assert not result["auto_accept"]
