"""Shared setup for the ledger tests. All products, cards and prices are invented."""

from types import SimpleNamespace

import pytest

from src.core.audit import audit
from src.core.changelog_manager import ChangelogManager
from src.core.models import Collection, CollectionCard, CollectionEntry, CollectionVariant
from src.core.persistence import PersistenceManager
from src.services import operations
from src.services.ledger.model import ItemRef, Valuation
from src.services.ledger.results import COPIES, COST_PARTS, MONEY, UNKNOWN, group, timeline
from src.services.ledger.service import LedgerService, TransactionInput
from src.services.sealed import prices
from src.services.sealed.openings import Assignment, OpeningService, StartOpening
from src.services.sealed.products import ProductInput, ProductService
from src.services.sealed.yugioh import CardInput
from src.services.ygo_api import ygo_service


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


class _Card(CardInput):
    __hash__ = object.__hash__  # so that tests can use cards as keys


def card(number, prefix="TDE", region="EN", rarity="Common", **more):
    return _Card(card_id=1000 + number, variant_id=f"v{prefix}{number}{rarity[:1]}", name=f"Test Card {number}",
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
    monkeypatch.setattr(ygo_service, "_cards_cache", {})
    for index in ("_cards_by_id", "_cards_by_name", "_cards_by_normalized_name", "_cards_by_passcode", "_variants_by_exact_set_code",
                  "_variants_by_format_safe_set_code"):
        monkeypatch.setattr(ygo_service, index, {})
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


def collection_with(world, copies, name="main.json"):  # noqa: F811
    """Save a collection with these copies per :func:`card`."""
    cards = {}
    for one, quantity in copies.items() if isinstance(copies, dict) else copies:
        found = cards.setdefault(one.card_id, CollectionCard(card_id=one.card_id, name=one.name))
        found.variants.append(CollectionVariant(variant_id=one.variant_id, set_code=one.set_code, rarity=one.rarity,
                                                entries=[CollectionEntry(quantity=quantity)]))
    world.store.save_collection(Collection(name=name, cards=list(cards.values())), name)


def check_results(world, results):  # noqa: F811
    """Every grouping tells the same story, and all of them the one of the balance."""
    book = world.ledger.book()
    balance, state = book.balance(), results.state()
    facts = state.facts()
    whole = results.results().totals
    for by in ("area", "item", "product", "opening", "set", "month"):
        totals, lines = group(facts, by, transactions=state.transactions, set_of=state.set_of)
        assert totals == whole
        for name in MONEY:
            assert sum(line.money[name] or 0 for line in lines) == (whole.money[name] or 0), (by, name)
            if whole.money[name] is None:
                assert all(line.money[name] in (None, 0) for line in lines), (by, name)
        for name in COPIES:
            assert sum(line.copies.get(name, 0) for line in lines) == whole.copies.get(name, 0), (by, name)
        for name in UNKNOWN:
            assert sum(line.unknown.get(name, 0) for line in lines) == whole.unknown.get(name, 0), (by, name)
        for line in lines if by != "month" else ():
            assert sum(line.money[part] or 0 for part in COST_PARTS) == (line.money["cost"] or 0), (by, line)
            assert (line.money["unrealized"] or 0) == ((line.money["held_value"] or 0) - (line.money["held_value_unknown_cost"] or 0)
                                                       - (line.money["held_cost"] or 0) + (line.money["held_cost_unpriced"] or 0))
    money = {name: value or 0 for name, value in whole.money.items()}
    assert money["money_out"] == balance["acquired"] + money["expenses"]
    assert money["from_openings_cost"] == money["opened_cost"]
    assert money["sold_cost"] == balance["sold"] and money["lost_cost"] == balance["lost"]
    assert money["on_the_way_cost"] == balance["on_the_way"]
    assert money["unassigned_cost"] == balance["not_spread"] + balance["not_shared"]
    assert money["held_cost"] + money["not_recorded_cost"] == balance["in_stock"] + balance["unopened_packs"] + balance["unrecorded_cards"]
    # Two halves of the time are the whole.
    days = sorted({fact.date for fact in facts if fact.date})
    if days:
        middle = days[len(days) // 2]
        early = group(facts, "total", transactions=state.transactions, until=middle)[0].money
        late = group([f for f in facts if f.date and f.date > middle], "total", transactions=state.transactions)[0].money
        assert all((early[n] or 0) + (late[n] or 0) == money[n] for n in MONEY)
        months = timeline(facts)
        known = [months[-1].net_so_far, whole.money["money_out"], whole.money["money_in"]]
        assert (known[0] or 0) == money["money_out"] - money["money_in"]
        assert known[0] is not None or not any(known[1:])


def correct_catalog(world, one, code, name="main.json"):  # noqa: F811
    """What a repair of the catalog does to a printing with a wrong code: collection and ledger together, one undo."""
    from src.services.collection_editor import CollectionEditor

    new = f"{one.variant_id}-right"

    def renamed(value):
        if isinstance(value, dict):
            return {key: renamed(part) for key, part in value.items()}
        if isinstance(value, list):
            return [renamed(part) for part in value]
        return {one.variant_id: new, f"{one.card_id}/{one.variant_id}": f"{one.card_id}/{new}", one.set_code: code}.get(value, value) if isinstance(value, str) else value

    def change(draft):
        for (kind, key), record in list(world.ledger.journal.records.items()):
            if renamed(record) != record:
                draft.put(kind, key, renamed(record))
        return {}

    def prepare(collection):
        assert CollectionEditor.correct_printing(collection, one.card_id, one.variant_id, new, code, one.rarity)
        return operations.Parts({"printings": [{"card_id": one.card_id, "from": one.variant_id, "to": new}]}, "Catalog repair: 1 printing corrected",
                                lambda key: world.ledger.run("Catalog repair", change, request_id=key))

    return world.operations.run("Catalog repair", prepare, collection=name).operation_id
