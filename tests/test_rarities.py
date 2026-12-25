"""One table of rarities."""

from src.core import rarities
from src.core.constants import RARITY_ABBREVIATIONS, RARITY_RANKING


def test_every_spelling_leads_to_exactly_one_rarity():
    owner = {}
    for rarity in rarities.RARITIES:
        for text in (rarity.name, rarity.short, *rarity.aliases):
            assert rarities.find(text) is rarity, text
            assert owner.setdefault(rarities.key(text), rarity.name) == rarity.name
        assert rarity.explanation and rarity.name not in rarity.explanation


def test_common_spellings_and_garbage():
    for text, name in {"scr": "Secret Rare", "StR": "Starlight Rare", "(QCScR)": "Quarter Century Secret Rare",
                       "PlScR": "Platinum Secret Rare", "PLatinum Secret Rare": "Platinum Secret Rare",
                       "Ultra Pharaoh’s Rare": "Pharaoh's Rare", "GR": "Ghost Rare", "UScR": "Ultra Secret Rare"}.items():
        assert rarities.find(text).name == name
    for text in ("New", "2", "Reprint", "", None, "European debut"):
        assert rarities.find(text) is None and rarities.order(text) == len(rarities.RARITIES)


def test_the_older_lists_follow_from_the_table():
    assert RARITY_RANKING[0] == "Ghost Rare" and RARITY_RANKING[-1] == "Common"
    assert RARITY_ABBREVIATIONS["Platinum Secret Rare"] == "PS" and set(RARITY_ABBREVIATIONS) == set(RARITY_RANKING)


def test_junk_is_told_from_a_rarity_that_is_only_new_to_the_table():
    assert all(map(rarities.is_junk, ("New", "new artwork", "2", "13", "Reprint", "", None, " New ")))
    assert not any(map(rarities.is_junk, ("Common", "UR", "New Year Secret Rare", "Overrush Rare")))


def test_what_the_app_shows_tells_every_rarity_from_the_others():
    all_ = rarities.RARITIES
    for shown in ([one.badge for one in all_], [one.tiny for one in all_], [one.short for one in all_]):
        assert len({rarities.key(text) for text in shown}) == len(all_)
    badges = {one.name: one.badge for one in all_}
    assert {text for text in badges.values() if len(text) <= 3} == {"C", "R", "SR", "UR", "ScR"}
    assert all(text[0].isdigit() or text.istitle() or "'s" in text for name, text in badges.items() if len(text) > 3)
    for name, text in {"Platinum Secret Rare": "Platinum Secret", "Gold Rare": "Gold", "Premium Gold Rare": "Premium Gold", "Gold Secret Rare": "Gold Secret",
                       "Quarter Century Secret Rare": "Quarter Century", "Collector's Rare": "Collector's", "Short Print": "Short Print", "Parallel Rare": "Parallel",
                       "Duel Terminal Normal Parallel Rare": "Duel Terminal Normal", "Duel Terminal Normal Rare Parallel Rare": "Duel Terminal Normal Rare"}.items():
        assert badges[name] == text


def test_the_forms_in_data_stay_and_the_tiny_ones_are_those_of_yugipedia():
    shown = {one.short: one.tiny for one in rarities.RARITIES if one.short != one.tiny}
    assert shown == {"PS": "PlScR", "PG": "PGR", "PhR": "URPR", "ScPhR": "ScRPR"}
    for short, tiny in shown.items():
        assert rarities.find(short) is rarities.find(tiny) is not None
