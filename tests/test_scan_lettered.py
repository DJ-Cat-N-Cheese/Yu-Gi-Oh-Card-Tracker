"""What a set code without letters means (#737)."""

import pytest


@pytest.mark.parametrize("listed, meant", [
    (("DS11-A012", "DS11-E012", "DS11-EN012"), "DS11-EN012"),
    (("DS11-A012", "DS11-E012"), "DS11-E012"),
])
def test_a_code_without_letters_prefers_the_en_printing_and_takes_an_asian_one_last(listed, meant, monkeypatch):
    from types import SimpleNamespace

    from src.services.scan_printings import Printings

    printings = Printings(dict)
    monkeypatch.setattr(printings, "of", lambda _: [SimpleNamespace(set_code=code) for code in listed])
    assert printings.lettered(1, "DS11-012") == meant
