"""Printings that are not released yet (#631): the full refresh leaves them out; those already here can be removed."""

import asyncio
import json
import os

import pytest

import src.services.unreleased as unreleased
import src.services.ygo_api as ygo_api
from src.core.audit import audit
from src.services import catalog_overlay
from tests.test_catalog_auto import _restore_rows, env  # noqa: F401 (fixtures)
from tests.test_catalog_base import _normal, _reloaded, _view, run

DAY = "2030-06-01"
SETS = [{"set_name": "Invented Out", "set_code": "OUT", "num_of_cards": 10, "tcg_date": "2002-03-08"},
        {"set_name": "Invented Soon", "set_code": "SOON", "num_of_cards": 10, "tcg_date": DAY}]


def _card(card_id, name, *codes):
    return {"id": card_id, "name": name, "type": "Normal Monster", "frameType": "normal", "desc": "Text.",
            "card_images": [{"id": card_id, "image_url": "https://example.test/a.jpg", "image_url_small": "https://example.test/s.jpg"}],
            "card_sets": [{"set_name": "Invented Soon" if code.startswith("SOON") else "Invented Out", "set_code": code,
                           "set_rarity": "Common", "set_price": "0"} for code in codes]}


class _Response:
    status_code = 200

    def __init__(self, body):
        self._body = body

    def json(self):
        return json.loads(json.dumps(self._body))


@pytest.fixture
def svc(tmp_path, monkeypatch):
    audit.set_directory(str(tmp_path / "audit"))
    monkeypatch.setattr(ygo_api, "DB_DIR", str(tmp_path / "db"))
    monkeypatch.setattr(ygo_api, "SETS_FILE", str(tmp_path / "db" / "sets.json"))
    monkeypatch.setattr(unreleased, "today", lambda: "2029-01-01")
    service = ygo_api.YugiohService()
    service.upstream = []
    monkeypatch.setattr(ygo_api.requests, "get",
                        lambda url, **_: _Response(SETS if url == ygo_api.SETS_API_URL else {"data": service.upstream}))
    yield service
    audit.set_directory(None)


def codes(service):
    return {c.id: sorted(s.set_code for s in c.card_sets) for c in asyncio.run(service.load_card_database("en"))}


def refresh(service, *cards):
    service.upstream = list(cards)
    asyncio.run(service.fetch_card_database("en"))


def test_the_full_refresh_does_not_take_over_what_is_not_released(svc):
    refresh(svc, _card(1, "Old Dragon", "OUT-EN001", "SOON-EN001"), _card(2, "Coming Mage", "SOON-EN002"),
            _card(1000, "Other", "OUT-EN009"))
    assert codes(svc) == {1: ["OUT-EN001"], 1000: ["OUT-EN009"]}
    assert svc.skipped_unreleased["en"] == 2


def test_the_full_refresh_takes_it_over_on_its_day(svc, monkeypatch):
    refresh(svc, _card(1, "Old Dragon", "OUT-EN001", "SOON-EN001"), _card(2, "Coming Mage", "SOON-EN002"))
    monkeypatch.setattr(unreleased, "today", lambda: DAY)
    refresh(svc, _card(1, "Old Dragon", "OUT-EN001", "SOON-EN001"), _card(2, "Coming Mage", "SOON-EN002"))
    assert codes(svc) == {1: ["OUT-EN001", "SOON-EN001"], 2: ["SOON-EN002"]}


def test_the_full_refresh_keeps_what_is_already_here(svc, monkeypatch):
    monkeypatch.setattr(unreleased, "today", lambda: DAY)
    refresh(svc, _card(1, "Old Dragon", "OUT-EN001", "SOON-EN001"))
    monkeypatch.setattr(unreleased, "today", lambda: "2029-01-01")
    refresh(svc, _card(1, "Old Dragon", "OUT-EN001", "SOON-EN001"))
    assert codes(svc) == {1: ["OUT-EN001", "SOON-EN001"]}


def test_what_yugipedia_announces_is_left_out_although_its_set_is_out(svc):
    from src.services.catalog_printings import PrintingStore

    PrintingStore().save_announced([{"set_code": "OUT-EN002", "rarity": "Common", "released": DAY}])
    refresh(svc, _card(1, "Old Dragon", "OUT-EN001", "OUT-EN002"))
    assert codes(svc) == {1: ["OUT-EN001"]}
    os.remove(PrintingStore().path("announced"))


# ------------------------------------------------------------------- what is in the card database already


@pytest.fixture
def clean(env, monkeypatch):  # noqa: F811
    """The card database of ``env`` with two printings, added by hand or import, of a set that is still to come."""
    from src.services import unreleased_cleanup, updates

    monkeypatch.setattr(unreleased_cleanup, "ygo_service", env.service)
    monkeypatch.setattr(updates, "catalog_updates", env.updates)
    monkeypatch.setattr(unreleased, "today", lambda: "2029-01-01")
    announced = [{"set_code": code, "rarity": "Ultra Rare", "released": DAY} for code in ("ALP-EN001", "BET-001")]
    env.updates.store.save_announced(announced)
    return unreleased_cleanup


def rows(clean):
    return {e.set_code: e for e in run(clean.listing("en"))}


def test_the_list_has_what_is_not_released(clean, env):  # noqa: F811
    assert {code: (e.released, e.in_use) for code, e in rows(clean).items()} == {"ALP-EN001": (DAY, False), "BET-001": (DAY, False)}


def test_removing_leaves_what_somebody_owns_or_has_waiting(clean, env, tmp_path):  # noqa: F811
    owned = rows(clean)["ALP-EN001"]
    env.owned.printings.ids.add(owned.variant_id)
    waiting = rows(clean)["BET-001"]
    session = tmp_path / "data" / "scans" / "session.json"
    session.parent.mkdir(parents=True)
    session.write_text(json.dumps({"items": {"1": {"card_id": waiting.card_id, "set_code": "BET-001", "rarity": "Ultra Rare"}}}))
    assert all(e.in_use for e in rows(clean).values())
    assert run(clean.remove("en")) == (0, None)


def test_removing_can_be_taken_back_and_ends_on_the_release_day(clean, env, monkeypatch):  # noqa: F811
    view = _view(env.service)
    removed, undo_id = run(clean.remove("en", [rows(clean)["BET-001"].variant_id]))
    assert removed == 1 and list(rows(clean)) == ["ALP-EN001"]
    assert "BET-001" not in [s["set_code"] for s in _view(env.service)[1]["card_sets"]]
    run(env.updates.edits.undo(undo_id))
    assert _view(env.service) == view
    run(clean.remove("en"))
    assert not rows(clean)
    from datetime import date as real

    class Later(real):
        @classmethod
        def today(cls):
            return real(2030, 6, 1)

    monkeypatch.setattr(catalog_overlay, "date", Later)
    assert _normal(_reloaded(env.service)) == _normal(view)


def test_a_deck_keeps_a_card_that_would_be_left_without_a_printing(clean, env):  # noqa: F811
    env.updates.store.save_announced([{"set_code": "DEL-EN071", "rarity": "Common", "released": DAY}])
    env.owned.cards.add(3)
    assert rows(clean)["DEL-EN071"].in_use


def test_a_removed_printing_that_was_added_by_hand_comes_back_on_its_day(clean, env, monkeypatch):  # noqa: F811
    """R1-06: what a set import added is the usual unreleased printing."""
    env.updates.store.save_announced([{"set_code": "NEW-EN001", "rarity": "Common", "released": DAY}])
    added = run(env.service.add_card_variant(1, "Invented New", "NEW-EN001", "Common", image_id=1))
    assert added is not None
    assert run(clean.remove("en", [added.variant_id]))[0] == 1
    assert "NEW-EN001" not in [s["set_code"] for s in _reloaded(env.service)[1]["card_sets"]] and "NEW-EN001" not in rows(clean)
    from datetime import date as real

    class Later(real):
        @classmethod
        def today(cls):
            return real(2030, 6, 1)

    monkeypatch.setattr(catalog_overlay, "date", Later)
    assert "NEW-EN001" in [s["set_code"] for s in _reloaded(env.service)[1]["card_sets"]]


@pytest.mark.parametrize("line", [
    {"card_id": 1, "set_code": "BET-001", "rarity": None},
    {"card_id": None, "set_code": None, "rarity": None, "codes": ["BET-001"], "rarities": []},
    {"card_id": 1, "set_code": "ALP-DE001", "rarity": None},
    {"card_id": 1, "set_code": "ALP-DE001", "rarity": "Ultra Rare"},  # an owned German copy has an id of its own
])
def test_what_waits_or_is_owned_in_any_form_of_the_printing_stays(clean, env, line):  # noqa: F811
    """R1-07"""
    listed = "ALP-EN001" if (line.get("set_code") or "").startswith("ALP") else "BET-001"
    folder = env.tmp / "data" / "scans"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "session.json").write_text(json.dumps({"items": {"a": {"id": "a", **line}}}))
    found = rows(clean)
    assert found[listed].in_use


def test_an_old_printing_whose_set_has_a_coming_reissue_counts_as_released(monkeypatch):
    """R1-13: without the set's own name, only if every set with the prefix is still to come."""
    monkeypatch.setattr(unreleased, "today", lambda: "2029-01-01")
    registry = {"old": {"code": "ALP", "name": "Alpha", "date": "2002-01-01"}, "again": {"code": "ALP", "name": "Alpha Again", "date": DAY}}
    find = unreleased.release_finder(registry, [])
    assert find("ALP-EN001", "Another name", "Rare") is None
    assert find("ALP-EN001", "Alpha Again", "Rare") == DAY


def test_a_damaged_file_refuses_the_removal_and_says_that_nothing_was_saved(clean, env):  # noqa: F811
    """R1-14"""
    from src.api import routes_catalog

    folder = env.tmp / "data" / "scans"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "session.json").write_text("{damaged")
    with pytest.raises(routes_catalog.HTTPException) as refused:
        run(routes_catalog.remove_unreleased(routes_catalog.UnreleasedRemove(variant_ids=["v"]), "en"))
    assert refused.value.status_code == 503 and "could not be read" in refused.value.detail
    assert "X-OpenYuGi-Nothing-Saved" in (refused.value.headers or {})
