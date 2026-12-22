"""The combined-operations service if it is part of the app, otherwise the little of it that saving scans uses."""

from __future__ import annotations

import importlib.util
from contextlib import ExitStack
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from src.core.persistence import PersistenceManager


@dataclass
class Parts:
    result: Dict[str, Any] = field(default_factory=dict)
    summary: str = ""
    ledger: Any = None
    follow: List[Dict[str, Any]] = field(default_factory=list)
    undo_follow: List[Dict[str, Any]] = field(default_factory=list)
    undoes: Optional[str] = None


@dataclass
class Done:
    result: Dict[str, Any]
    operation_id: str
    replayed: bool = False
    warnings: List[str] = field(default_factory=list)


class OperationPending(RuntimeError):
    pass


class FakeOperations:
    def __init__(self, store: PersistenceManager) -> None:
        self.store, self.stores, self.open, self.done = store, {}, [], {}

    def add_store(self, name: str, apply: Any) -> None:
        self.stores[name] = apply

    def pending(self) -> List[Dict[str, Any]]:
        return list(self.open)

    def recover(self) -> int:
        for record in list(self.open):
            for step in record["follow"]:
                self.stores[step["store"]]({**step["data"], "operation_id": record["id"], "undoes": record["undoes"]})
            self.open.remove(record)
        return len(self.open)

    def run(self, name: str, prepare: Any, *, collection: str, locks: Any = (), **_options: Any) -> Done:
        self.recover()
        with ExitStack() as held:
            for lock in locks:
                held.enter_context(lock())
            loaded = self.store.load_collection(collection)
            before = loaded.model_copy(deep=True)
            parts = prepare(loaded)
            self.store.save_collection(loaded, collection)
            record = {"id": f"co-{len(self.done)}", "follow": parts.follow, "undo_follow": parts.undo_follow, "undoes": parts.undoes,
                      "before": before, "collection": collection}
            self.done[record["id"]] = record
            self.open.append(record)
            try:
                self.recover()
            except Exception:
                pass  # saved; finished later
        return Done(parts.result, record["id"])

    def undo(self, operation_id: str) -> Done:
        old = self.done[operation_id]
        return self.run("undo", lambda loaded: (setattr(loaded, "cards", old["before"].cards),
                                                Parts(follow=old["undo_follow"], undoes=operation_id))[1], collection=old["collection"])


def operations_for(folder: Any, store: PersistenceManager, monkeypatch: Any) -> Any:
    if not importlib.util.find_spec("src.services.operations"):
        return FakeOperations(store)
    from src.core.changelog_manager import ChangelogManager
    from src.services import operations

    monkeypatch.setattr(operations, "RETRY_SECONDS", 3600)
    return operations.Operations(str(folder / "operations"), store=store, changelog=ChangelogManager(str(folder / "changelogs")))
