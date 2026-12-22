"""Shared setup for the ledger tests. All products, cards and prices are invented."""

from types import SimpleNamespace

import pytest

from src.core.audit import audit
from src.core.changelog_manager import ChangelogManager
from src.core.persistence import PersistenceManager
from src.services import operations
from src.services.ledger.model import ItemRef, Valuation
from src.services.ledger.service import LedgerService, TransactionInput
from src.services.sealed import prices
from src.services.sealed.openings import Assignment, OpeningService, StartOpening
from src.services.sealed.products import ProductInput, ProductService
from src.services.sealed.yugioh import CardInput


class FakePrices:
    """Prices by card id; everything else has none."""

    def __init__(self):
        self.cents = {}
        self.asked = []

    def quote(self, item, day):
        self.asked.append((item.key, day))
        amount = self.cents.get(item.key.split("/")[0])
        if amount is None:
            return Valuation(as_of=day, rule="test-1")
        return Valuation(amount=amount, as_of=day, price_date=day, low=amount, high=amount, confidence="medium",
                         rule="test-1", sources=[{"source": "fictional", "amount": amount}])


def card(number, prefix="TDE", region="EN", rarity="Common", **more):
    return CardInput(card_id=1000 + number, variant_id=f"v{prefix}{number}{rarity[:1]}", name=f"Test Card {number}",
                     set_code=f"{prefix}-{region}{number:03d}", rarity=rarity, **more)


def thing(key="a", kind="card", **facets):
    return ItemRef(kind=kind, key=key, label=f"Thing {key}", facets=facets)


def tx(type, *lines, date="2026-12-01", **more):
    return TransactionInput(type=type, date=date, lines=list(lines), **more)


def line(key="a", quantity=1, amount=None, **more):
    return {"item": thing(key), "quantity": quantity, "amount": amount, **more}


@pytest.fixture
def world(tmp_path, monkeypatch):
    audit.set_directory(str(tmp_path / "audit"))
    ledger = LedgerService(str(tmp_path / "ledger" / "journal.jsonl"))
    fake = FakePrices()
    monkeypatch.setattr(prices, "price_adapter", fake)
    store = PersistenceManager(data_dir=str(tmp_path / "collections"), decks_dir=str(tmp_path / "decks"))
    combined = operations.Operations(str(tmp_path / "operations"), ledger=ledger, store=store,
                                     changelog=ChangelogManager(str(tmp_path / "changelogs")))
    monkeypatch.setattr(operations, "operations", combined)
    w = SimpleNamespace(ledger=ledger, store=store, operations=combined, products=ProductService(ledger), openings=OpeningService(ledger), prices=fake,
                        path=ledger.path, refs=0)

    def product(name="Test Defenders Box", sets=("TDE",), packs=3, cards=4, **more):
        fields = dict(name=name, type="booster_box", set_codes=list(sets), packs_per_box=packs, cards_per_pack=cards)
        return w.products.create(ProductInput(**{**fields, **more})).result["id"]

    def stock(product_id, quantity=1, total="12.00", date="2026-12-01", language="EN"):
        return w.products.add_stock(product_id, quantity, date, total=total, language=language).result["id"]

    def start(product_id, date="2026-12-05", **more):
        return w.openings.start(StartOpening(product_id=product_id, date=date, **more)).result["id"]

    def assign(*cards, preferred=None, **more):
        given = []
        for one in cards:
            w.refs += 1
            given.append(Assignment(card=one, source_ref=f"scan-{w.refs}", **more))
        return w.openings.assign(given, preferred_id=preferred)[1]

    def running_box(total="12.00", language="EN", **more):
        product_id = product(**more)
        stock(product_id, total=total, language=language)
        return start(product_id)

    w.product, w.stock, w.start, w.assign, w.running_box = product, stock, start, assign, running_box
    w.view = w.openings.view
    yield w
    audit.set_directory(None)
