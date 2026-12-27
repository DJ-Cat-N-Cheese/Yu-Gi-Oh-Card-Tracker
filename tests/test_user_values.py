"""Multi-user: the value of every account's collections, per day, each in its own place."""

import json
import os

from src.core import persistence as persistence_module
from src.core import user_scope
from src.core.actor_context import Actor, acting_as
from tests.web_helpers import server  # noqa: F401  (fixture)
from src.services import users
from src.services.collection_values import CollectionTotals
from src.services.value_job import ValueJob
from tests.test_market_values import collection, run, world  # noqa: F401  (fixture)


def test_every_account_gets_its_own_totals_even_with_the_same_file_name(world, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.chdir(tmp_path)
    user_scope.forget_instances()
    try:
        run(world)  # the prices of the cards
        owner = users.user_store.list()[0]
        other = users.user_store.create("alex", "alex-password")
        store = persistence_module.persistence
        with acting_as(Actor(kind="user", name="admin", user_id=owner.id)):
            store.save_collection(collection((3, "PLN-EN003", "Ultra Rare", 2)), "Main.json")  # 2 x 30
        with acting_as(Actor(kind="user", name="alex", user_id=other.id)):
            store.save_collection(collection((3, "PLN-EN003", "Ultra Rare", 5)), "Main.json")  # 5 x 30
        totals = CollectionTotals(world.book, lambda: store, lambda: world.today.day)
        job = ValueJob(world.book, totals, lambda: None)
        recorded = job._record_all()
        assert (recorded["collections"], recorded["accounts"], recorded["failed"]) == (2, 2, [])
        histories = {}
        for user_id in (owner.id, other.id):
            with acting_as(Actor(kind="user", name="x", user_id=user_id)):
                histories[user_id] = totals.history("Main.json")
        assert histories[owner.id] != histories[other.id]
        assert os.path.exists(tmp_path / "data" / "users" / other.id / "prices" / "collection_totals.json")
        mine = json.loads(open(tmp_path / "data" / "users" / other.id / "prices" / "collection_totals.json").read())
        assert list(mine["collections"]) == ["Main.json"]
        assert job._written_today()
    finally:
        user_scope.forget_instances()



def test_saving_scans_finds_the_operations_module_through_the_per_account_stand_in():
    """scan_saving reads Parts from the module of the operations it is given; the stand-in's own module has none."""
    import importlib

    from src.services import operations as module

    own = module.operations.current() if hasattr(module.operations, "current") else module.operations
    assert importlib.import_module(type(own).__module__).Parts is module.Parts


def test_the_api_uses_the_accounts_own_operations_and_never_a_second_one_for_its_folder(server, tmp_path, monkeypatch):  # noqa: F811
    """A second Operations for the same folder took the ledger's lock over, and an undo of a sale then waited 15 s for
    itself ("another process has been writing")."""
    from src.api import common
    from src.core import persistence as persistence_module
    from src.core import user_scope
    from src.services import operations as operations_module

    monkeypatch.chdir(tmp_path)
    user_scope.forget_instances()
    monkeypatch.setattr(common, "persistence", persistence_module.persistence)
    try:
        with acting_as(Actor(kind="user", name="admin", user_id=None)):
            first = common.operations_service()
            assert first is operations_module.operations.current() and common.operations_service() is first
            assert first.ledger.hold_corrections == first._exclusive  # the ledger's lock is still this one's
    finally:
        user_scope.forget_instances()
