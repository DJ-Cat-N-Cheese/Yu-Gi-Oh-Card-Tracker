import json

import pytest

from src.services.scanner.accuracy import AcceptAccuracy, upper_bound


def test_accepts_and_corrections_are_counted_once(tmp_path):
    path = tmp_path / "accuracy.json"
    count = AcceptAccuracy(str(path))
    assert count.summary() == dict(accepted=0, corrected=0, fields={}, at_most=None)
    for item in ("a", "b", "b", "c"):
        count.accepted(item)
    for item, field in (("b", "rarity"), ("b", "rarity"), ("b", "set_code"), ("from review", "rarity")):
        count.corrected(item, field)
    result = AcceptAccuracy(str(path)).summary()
    assert (result["accepted"], result["corrected"], result["fields"]) == (3, 1, {"rarity": 1, "set_code": 1})
    assert [p.name for p in tmp_path.iterdir()] == ["accuracy.json"]


def test_a_damaged_file_is_not_silently_replaced(tmp_path):
    path = tmp_path / "accuracy.json"
    path.write_text("{broken")
    with pytest.raises(json.JSONDecodeError):
        AcceptAccuracy(str(path)).accepted("a")
    assert path.read_text() == "{broken"


@pytest.mark.parametrize("wrong, total, bound", [(0, 26, .1088), (0, 300, .0099), (1, 100, .0466), (3, 3, 1.)])
def test_the_bound(wrong, total, bound):
    assert upper_bound(wrong, total) == pytest.approx(bound, abs=2e-4)
