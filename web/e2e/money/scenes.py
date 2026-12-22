"""Servers of their own for the tests of damaged and older money files, and what happens to those files.

A damaged ledger stops every other test, so such a test asks the shared server for one of its own (``ownServer.ts``)
and damages the real files of that one. All orders are invented.
"""

import json
import os
import signal
import socket
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List

from fastapi import FastAPI
from fastapi.routing import APIRoute

OWN = "WEB_TEST_OWN_SERVER"
PDF = b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n2 0 obj<</Type/Pages/Count 0/Kids[]>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n"
_children: Dict[int, subprocess.Popen] = {}
_restore: List[Callable[[], None]] = []


def _start() -> Dict[str, Any]:
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    # The other end of its input closes when this server ends, however that happens; then it ends too.
    _children[port] = subprocess.Popen([sys.executable, str(Path(__file__).resolve().parent.parent / "server.py")], cwd="/",
                                       env={**os.environ, "WEB_TEST_PORT": str(port), OWN: "1"}, stdin=subprocess.PIPE)
    return {"address": f"http://127.0.0.1:{port}", "port": port}


def _stop(port: int) -> None:
    child = _children.pop(port)
    child.stdin.close()
    try:
        child.wait(10)
    except subprocess.TimeoutExpired:
        child.kill()


def _end_with_parent() -> None:
    sys.stdin.read()
    os.kill(os.getpid(), signal.SIGTERM)


def _ledger_lines() -> List[bytes]:
    from src.services.ledger.service import ledger_service

    return Path(ledger_service.path).read_bytes().splitlines()


def _write_ledger(lines: List[bytes]) -> None:
    from src.services.ledger.service import ledger_service

    Path(ledger_service.path).write_bytes(b"".join(line + b"\n" for line in lines))


def _drop(line: int) -> None:
    lines = _ledger_lines()
    _write_ledger(lines[:line - 1] + lines[line:])


def _cut(keep: int) -> None:
    """An older copy of the file is put back."""
    _write_ledger(_ledger_lines()[:keep])


def _unreadable(line: int) -> None:
    lines = _ledger_lines()
    _write_ledger([*lines[:line - 1], b"unreadable", *lines[line:]])


def _newer() -> None:
    from src.services.ledger.journal import chain, claimed_sum

    lines = _ledger_lines()
    entry = json.loads(lines[-1])
    entry.pop("sum")
    body = json.dumps({**entry, "v": entry["v"] + 1, "seq": entry["seq"] + 1}).encode()
    _write_ledger([*lines, body[:-1] + b',"sum":"' + chain(claimed_sum(lines[-1]), body).encode() + b'"}'])


def _disk_full(file: str) -> None:
    """The collection cannot be saved any more, and the ledger cannot take its part back."""
    from src.services.ledger.service import ledger_service

    replace = os.replace

    def full(*_args: Any, **_kwargs: Any) -> None:
        raise OSError(28, "No space left on device")

    def restore() -> None:
        os.replace = replace
        del ledger_service.undo

    os.replace = lambda a, b, **more: full() if os.path.basename(b) == file else replace(a, b, **more)
    ledger_service.undo = full
    _restore.append(restore)


def _changed_meanwhile(file: str) -> int:
    """There is space again, but somebody changed the same cards before the app could finish."""
    from src.core.persistence import persistence
    from src.services.operations import operations

    while _restore:
        _restore.pop()()

    def more(collection: Any) -> bool:
        collection.cards[0].variants[0].entries[0].quantity += 5
        return True

    persistence.update_collection(file, more)
    return operations.recover()


def _old_orders() -> None:
    """The purchase list of older versions, with everything that needs a look."""
    from src.services.purchases_service import PurchaseItem, PurchaseOrder
    from src.services.purchases_service import purchases_service

    def one(number: int, quantity: int = 1, price: float = 0.0, **more: Any) -> Dict[str, Any]:
        return {"card_id": 1000 + number, "variant_id": f"v{number}-0", "card_name": f"Card {number}", "set_code": f"DS{10 + number % 16}-EN{number:03}",
                "rarity": "Rare", "quantity": quantity, "unit_price": price, "condition": "Near Mint", "language": "EN", "collection": "Demo.json", **more}

    def order(id: str, *items: Dict[str, Any], **more: Any) -> PurchaseOrder:
        fields = {"platform": "cardmarket", "external_order_id": f"77{id}", "seller": f"Fictional {id}", "order_date": "2025-10-03", "source": "cardmarket-import",
                  "created_at": "2025-10-04T10:00:00+00:00", "updated_at": "2025-10-04T10:00:00+00:00", **more}
        return PurchaseOrder(id=id, **fields, items=[PurchaseItem(**item) for item in items])

    orders = [
        order("plain", one(1, 3, 0.3333), one(2, 1, 9.95), shipping=1.4, fees=0.1, total=12.45, received_date="2025-10-06", notes="Well packed", attachments=["plain-a.pdf"]),
        order("sealed", {"kind": "sealed", "product_name": "Fictional Booster Box", "quantity": 2, "unit_price": 45.0, "language": "EN"}, one(3, 1, 2.0), total=None),
        order("unknown", one(4, 2, 0.0), one(5, 1, 1.0), shipping=1.0, total=5.0),
        order("nodate", one(8, 1, 4.0), order_date=None, total=4.0),
        order("empty", total=7.5),
        order("undone", one(9, 2, 1.0, added_to_collection=False), status="undone", total=2.0),
        order("dollar", one(10, 1, 6.0), currency="USD"),
        order("elsewhere", one(299, 1, 3.0), total=3.0),
    ]
    Path(purchases_service.attachments_dir).mkdir(parents=True, exist_ok=True)
    (Path(purchases_service.attachments_dir) / "plain-a.pdf").write_bytes(PDF)
    Path(purchases_service.path).write_text(json.dumps({"schema_version": 1, "orders": {o.id: o.model_dump(mode="json") for o in orders}}), encoding="utf-8")


def _lose_pdf() -> None:
    from src.services.purchases_service import purchases_service

    (Path(purchases_service.attachments_dir) / "plain-a.pdf").unlink()


SCENES = {"drop": _drop, "cut": _cut, "unreadable": _unreadable, "newer": _newer, "disk-full": _disk_full, "changed-meanwhile": _changed_meanwhile,
          "old-orders": _old_orders, "lose-pdf": _lose_pdf}


def install(app: FastAPI) -> None:
    if os.environ.get(OWN):  # only here may the files be damaged
        threading.Thread(target=_end_with_parent, daemon=True).start()
        for name, scene in SCENES.items():
            app.router.routes.insert(0, APIRoute(f"/e2e/money/{name}", scene, methods=["POST"]))
        return
    app.router.routes.insert(0, APIRoute("/e2e/money/server", _start, methods=["POST"]))
    app.router.routes.insert(0, APIRoute("/e2e/money/server/{port}", _stop, methods=["DELETE"]))
