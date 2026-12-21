"""OCR confusion corrections (#666), with real catalog codes as fixtures."""
from types import SimpleNamespace as NS

import pytest

from src.services.scanner import hybrid
from src.services.scanner.ocr_confusion import LOOKALIKE, PAIRS, correct_code, correct_passcode, correct_text

# Real catalog codes (card_db, December 2026). Special products break the PREFIX-EN000 shape.
REAL = {
    "SBC1-ENE02", "SBC1-ENF02",      # Streets of Battle City: E/F sections, both exist
    "DP06-EN001", "DPDG-EN001",      # 0/D and 6/G: both exist
    "L26D-ENS36", "CT05-ENS01",      # Speed Duel / tin specials with S in the number
    "TLM-ENSE2", "ROTD-ENSP1",       # special-edition and sneak-peek numbers
    "BOX1-EN002", "SHVI-DE011",
}


def exists(code):
    return code in REAL


@pytest.mark.parametrize("a,b", PAIRS)
def test_every_pair_is_a_look_alike_both_ways(a, b):
    assert b in LOOKALIKE[a] and a in LOOKALIKE[b]


@pytest.mark.parametrize("read,want", [
    ("L26D-EN536", "L26D-ENS36"),    # S read as 5 in a special number
    ("CT05-EN501", "CT05-ENS01"),
    ("TLM-EN5E2", "TLM-ENSE2"),
    ("ROTD-EN5P1", "ROTD-ENSP1"),
    ("SHVI-DEO11", "SHVI-DE011"),    # 0 read as O
    ("SHVI-DE0I1", "SHVI-DE011"),    # 1 read as I
    ("B0X1-EN002", "BOX1-EN002"),    # O read as 0 in a prefix
    ("BOXI-EN0O2", "BOX1-EN002"),    # two glyphs
    ("SHV1-DE011", "SHVI-DE011"),
])
def test_one_real_look_alike_is_corrected(read, want):
    fix = correct_code(read, exists)
    assert fix.status == "corrected" and fix.value == want


def test_real_special_number_is_kept_not_corrected():
    # ENS36 is real and EN536 is not: the read stays as it is.
    fix = correct_code("L26D-ENS36", exists)
    assert fix.status == "exact" and fix.value == "L26D-ENS36"


@pytest.mark.parametrize("read,other", [
    ("SBC1-ENE02", "SBC1-ENF02"), ("SBC1-ENF02", "SBC1-ENE02"),
    ("DP06-EN001", "DPDG-EN001"), ("DPDG-EN001", "DP06-EN001"),
])
def test_read_and_a_real_look_alike_are_ambiguous(read, other):
    fix = correct_code(read, exists)
    assert fix.status == "ambiguous" and fix.options == [read, other]


def test_several_real_look_alikes_without_the_read_are_ambiguous():
    fix = correct_code("DP0G-EN001", exists)  # one edit from both DP06 and DPDG
    assert fix.status == "ambiguous" and set(fix.options) == {"DP06-EN001", "DPDG-EN001"} and fix.value is None


def test_no_real_variant_leaves_the_read_unchanged():
    fix = correct_code("ZZZZ-EN999", exists)
    assert fix.status == "unknown" and fix.value == "ZZZZ-EN999" and not fix.options


def test_passcodes():
    cards = {46986414, 89631139}
    assert correct_passcode("46986414", cards.__contains__).status == "exact"
    fix = correct_passcode("4698G4I4", cards.__contains__)
    assert fix.status == "corrected" and fix.value == "46986414"
    assert correct_passcode("12345678", cards.__contains__).status == "unknown"
    # Each look-alike letter has one digit, and a digit's look-alikes are letters, so an
    # exact digit read has no other real passcode within the table.
    assert correct_passcode("89631139", {89631139, 89637139}.__contains__).status == "exact"


def test_text_scan_ignores_words():
    fixes = correct_text("SHVI-DEO11 DESTROYS 4698G4I4 12345ABC", exists, {46986414}.__contains__)
    assert [(f.kind, f.status) for f in fixes] == [("code", "corrected"), ("passcode", "corrected")]


# --------------------------------------------------------------------------- hybrid integration

def card(cid, name, code):
    printing = NS(set_code=code, set_rarity="Ultra Rare", image_id=cid, variant_id=str(cid))
    return NS(id=cid, name=name, card_sets=[printing], desc="This monster destroys another card.")


CARDS = {"en": [card(101, "Speed Dragon", "L26D-ENS36"),
                card(202, "Battle Knight", "SBC1-ENE02"), card(203, "Battle Mage", "SBC1-ENF02")]}


def test_corrected_code_is_evidence_but_never_auto_accepts():
    evidence = hybrid.Evidence(hybrid.Catalog(CARDS), [["Speed Dragon"], ["L26D-EN536"]])
    assert evidence.codes == {"L26D-ENS36"} and evidence.signals["code"] == {101}
    assert [c.status for c in evidence.corrections] == ["corrected"]
    report = {"match_result": {"auto_accept": True, "identity_confident": True,
                               "candidates": [{"card_id": 101, "set_code": "L26D-ENS36"}]}}
    evidence.fuse(report)
    match = report["match_result"]
    assert not match.get("hybrid_verified") and match["auto_accept"] is False
    assert match["hybrid"]["ocr_corrections"][0]["value"] == "L26D-ENS36"
    assert match["suggestion"]["card_id"] == 101


def test_ambiguous_read_goes_to_review_with_both_options():
    evidence = hybrid.Evidence(hybrid.Catalog(CARDS), [["Battle Knight"], ["SBC1-ENE02"]])
    assert evidence.codes == {"SBC1-ENE02", "SBC1-ENF02"}
    report = {"match_result": {}}
    evidence.fuse(report)
    match = report["match_result"]
    assert match["auto_accept"] is False and match["hybrid"]["conflict"]
    assert match["hybrid"]["ocr_corrections"][0]["options"] == ["SBC1-ENE02", "SBC1-ENF02"]


def test_unique_exact_read_is_untouched():
    evidence = hybrid.Evidence(hybrid.Catalog(CARDS), [["Speed Dragon"], ["L26D-ENS36"]])
    assert evidence.codes == {"L26D-ENS36"} and evidence.corrections == []


def test_lab_confusion_check_uses_the_scanner_catalog(monkeypatch):
    from src.services.scanner import lab, localized

    catalog = hybrid.Catalog(CARDS)
    monkeypatch.setattr(localized, "scanner_catalog", lambda service, existing: catalog)
    manager = NS(_state=NS(hybrid_catalog=None))
    rows = lab.confusion_check("L26D-EN536 SBC1-ENE02", manager)
    assert [(r["read"], r["status"]) for r in rows] == [("L26D-EN536", "corrected"), ("SBC1-ENE02", "ambiguous")]
    assert rows[1]["options"] == ["SBC1-ENE02", "SBC1-ENF02"]


def test_leading_zero_o_is_left_to_the_numeric_review():
    # BOX1-ENO23: #665's numeric review owns single-edit EN O/0 in the number's first digit.
    catalog = hybrid.Catalog({"en": [card(7, "Box Monster", "BOX1-EN023")]})
    evidence = hybrid.Evidence(catalog, [["Box Monster"], ["BOX1-ENO23"]])
    assert evidence.codes == {"BOX1-ENO23"} and evidence.corrections == []
    assert evidence._corrected("BOX1-ENO23") == "BOX1-ENO23"


def test_non_en_leading_zero_o_is_still_corrected():
    # #665 only owns EN0xx reads; non-EN (SHVI-DEO11) must still be corrected here.
    catalog = hybrid.Catalog({"de": [card(8, "Schattenmonster", "SHVI-DE011")]})
    de_ev = hybrid.Evidence(catalog, [["Schattenmonster"], ["SHVI-DEO11"]])
    assert de_ev.codes == {"SHVI-DE011"} and [c.status for c in de_ev.corrections] == ["corrected"]
    assert de_ev._corrected("SHVI-DEO11") == "SHVI-DE011"


@pytest.mark.parametrize("code", ["TLM-ENSE2", "ROTD-ENSP1", "BLAR-EN10K"])
def test_exact_special_product_codes_are_kept_in_hybrid_reads(code):
    catalog = hybrid.Catalog({"en": [card(9, "Promo Dragon", code)]})
    evidence = hybrid.Evidence(catalog, [["Promo Dragon"], [code]])
    assert evidence.codes == {code}
    assert evidence.signals["code"] == {9}
    assert evidence.corrections == []
