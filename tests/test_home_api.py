"""``GET /home``: what waits, what was spent, and a part that cannot be read is named instead of looking like nothing."""

from datetime import date
from types import SimpleNamespace as Fake

import pytest

from src.api import routes_home
from src.core.changelog_manager import ChangelogManager
from src.services.catalog_overlay import OverlayStore
from src.services.money_entries import Claim
from src.services.sealed.openings import OpeningService
from tests.ledger_helpers import world  # noqa: F401
from tests.web_helpers import WEB, server  # noqa: F401


def asks(questions=(), groups=()):
    return Fake(questions=lambda: [{"kind": kind} for kind in questions],
                repair=Fake(status=lambda: {"groups": [{"topic": topic, "quiet": ":" in topic, "entries": [{}] * count} for topic, count in groups]}))


NO_QUESTIONS = asks()


@pytest.fixture
def home(server, tmp_path, monkeypatch):  # noqa: F811
    """Everything it asks is empty, until a test says otherwise."""
    monkeypatch.setattr(routes_home, "scanning", Fake(scan_session=Fake(counts=lambda: {"needs_review": 0})))
    monkeypatch.setattr(routes_home, "openings", Fake(opening_service=Fake(views=lambda running: [])))
    monkeypatch.setattr(routes_home, "drafts", Fake(import_draft_service=Fake(list=list)))
    monkeypatch.setattr(routes_home, "updates", Fake(update_scheduler=Fake(status=lambda: {"sources": []}), catalog_updates=NO_QUESTIONS))
    monkeypatch.setattr(routes_home, "MoneyEntries", lambda _: Fake(to_claim=lambda: Claim(0, [], {}, 0)))
    monkeypatch.setattr(routes_home, "purchases_service", Fake(spend_summary=lambda: {"orders": 0, "per_currency": {}, "per_month": {}}))
    monkeypatch.setattr(routes_home, "ygo_service", Fake(overlay=OverlayStore(lambda: str(tmp_path / "overlay.json"))))
    client = server.browser()

    def ask():
        answer = client.get("/api/v1/home", headers=WEB)
        assert answer.status_code == 200, answer.text
        return answer.json()

    return Fake(ask=ask, patch=lambda name, value: monkeypatch.setattr(routes_home, name, value))


def test_nothing_waits(home):
    assert home.ask() == {"scans_to_check": 0, "openings": [], "imports": [], "failed_updates": [], "own_changes": {"missing": 0, "damaged": False}, "failed": [],
                          "card_questions": {}, "to_claim": {"copies": 0, "shops": [], "amounts": {}, "without_price": 0},
                          "money": {"orders": 0, "total": {}, "this_month": {}}}


def test_what_waits_and_what_was_spent(home, world):  # noqa: F811
    home.patch("scanning", Fake(scan_session=Fake(counts=lambda: {"needs_review": 2, "skipped": 0})))
    product = world.product(packs=24, cards=9)
    world.stock(product, 1)
    world.start(product)
    home.patch("openings", Fake(opening_service=OpeningService(world.ledger)))
    draft = Fake(id="a" * 32, filename="order.pdf", kind="cardmarket_pdf", total_rows=0, rows=[1, 2], state="ready")
    saved = Fake(**{**vars(draft), "state": "committed"})
    home.patch("drafts", Fake(import_draft_service=Fake(list=lambda: [draft, saved])))
    home.patch("updates", Fake(update_scheduler=Fake(status=lambda: {"sources": [
        {"title": "Prices", "on": True, "last_error": "HTTP 503"}, {"title": "Off", "on": False, "last_error": "old"},
        {"title": "Cards", "on": True, "last_error": None}]}), catalog_updates=asks(["artwork", "artwork", "printing"], [("rarity", 3), ("other_code:DE", 15)])))
    home.patch("MoneyEntries", lambda _: Fake(to_claim=lambda: Claim(2, ["Slow Shop"], {"EUR": 270}, 1)))
    month = date.today().isoformat()[:7]
    home.patch("purchases_service", Fake(spend_summary=lambda: {
        "orders": 3, "per_currency": {"EUR": {"total": 20.5}, "USD": {"total": 4}}, "per_month": {month: {"EUR": 10.0}, "2020-01": {"USD": 4}}}))
    answer = home.ask()
    assert answer["scans_to_check"] == 2
    (opening,) = answer["openings"]
    assert (opening["pack"], opening["packs_closed"]) == (1, 24) and opening["name"]
    assert answer["imports"] == [{"id": "a" * 32, "filename": "order.pdf", "kind": "cardmarket_pdf", "rows": 2}]
    assert answer["failed_updates"] == ["Prices"]
    assert answer["card_questions"] == {"artwork": 2, "printing": 1, "rarity": 3}
    assert answer["to_claim"] == {"copies": 2, "shops": ["Slow Shop"], "amounts": {"EUR": 2.7}, "without_price": 1}
    assert answer["money"] == {"orders": 3, "total": {"EUR": 20.5, "USD": 4.0}, "this_month": {"EUR": 10.0}}


def test_a_part_that_cannot_be_read_is_named_and_hides_nothing_else(home):
    def broken():
        raise OSError("not readable")

    home.patch("scanning", Fake(scan_session=Fake(counts=broken)))
    answer = home.ask()
    assert answer["scans_to_check"] is None and answer["failed"] == ["scans_to_check"]
    assert answer["openings"] == [] and answer["money"]["orders"] == 0


def test_added_counts_new_copies_only(tmp_path):
    log = ChangelogManager(str(tmp_path))
    step = lambda action, variant, quantity, card=1: {"action": action, "quantity": quantity, "card_data": {"card_id": card, "variant_id": variant}}  # noqa: E731
    one = lambda *of: log.log_change("a.json", of[0], step(*of)["card_data"], of[2])  # noqa: E731
    added = lambda: [(row["variant_id"], row["copies"]) for row in log.added_since("a.json", 0)]  # noqa: E731
    one("ADD", "v1", 3)
    one("ADD", "v2", 1, 2)
    log.log_batch_change("a.json", "Move", [step("REMOVE", "v1", 2), step("ADD", "v1", 2)])
    log.log_batch_change("a.json", "Another printing", [step("REMOVE", "v1", 1), step("ADD", "v3", 1)])
    assert added() == [("v2", 1), ("v1", 3)]
    one("REMOVE", "v1", 2)
    one("REMOVE", "v9", 4, 9)  # was there before
    log.log_batch_change("a.json", "Import", [step("ADD", "v1", 1), step("ADD", "v9", 2, 9)])
    assert added() == [("v9", 2), ("v1", 2), ("v2", 1)]
    log.undo_last_change("a.json")
    assert added() == [("v2", 1), ("v1", 1)]
    assert log.added_since("a.json", 9e12) == []
