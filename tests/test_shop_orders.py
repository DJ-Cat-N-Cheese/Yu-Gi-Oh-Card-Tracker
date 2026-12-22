"""The confirmation of any other shop, sent by an agent, lands in the same preview as a Cardmarket order. The shop is invented."""

import ast
import re
import socket
from pathlib import Path

import pytest

from src.services.import_drafts import reader
from tests.ledger_helpers import world  # noqa: F401
from tests.test_cardmarket_text import PURCHASE
from tests.test_import_drafts import api, imports, make_pdf, read  # noqa: F401
from tests.test_ledger_api import ok
from tests.test_mcp_evening import evening  # noqa: F401

ROOT = Path(__file__).parent.parent


def shop_order(**more):
    return {"site": "Kartenturm Beispielshop", "reference": "KT-1001", "currency": "EUR", "shipping": "4.90", "total": "60.90",
            "moments": {"ordered": "2026-11-03T14:02", "paid": "2026-11-03"},
            "lines": [{"name": "Test Dragon", "code": "TDE-EN001", "rarity": "Ultra Rare", "language": "EN", "condition": "NM",
                       "first_edition": True, "quantity": 2, "price": "3.00"},
                      {"kind": "sealed", "name": "Test Defenders Booster Box", "code": "TDE", "language": "EN", "price": "50.00"}], **more}


def test_an_order_lands_in_the_same_preview(imports, api):  # noqa: F811
    draft = ok(api("POST", "/imports/orders", {"order": shop_order()}, key="s-1"), 201)
    assert (draft["source"]["kind"], draft["state"], draft["order"]["reference"], draft["order"]["date"]) == ("shop_order", "ready", "KT-1001", "2026-11-03")
    assert draft["order"]["moments"]["ordered"] == "2026-11-03T14:02" and draft["options"]["record_purchase"]
    assert draft["money"]["total"] == "60.90" and draft["order"]["adds_up"]
    rows = ok(api("GET", f"/imports/{draft['id']}/rows", scope="read"))["rows"]
    assert [(row["kind"], row["status"]) for row in rows] == [("card", "new"), ("sealed", "needs_decision")]
    assert rows[0]["source_text"] == "2x Test Dragon | TDE-EN001 | Ultra Rare | EN | NM | 1st Edition | 3.00 EUR"
    assert imports.ledger.records("tx", dict) == {}  # nothing is saved yet


def test_sent_twice_makes_one_order(imports, api):  # noqa: F811
    order = shop_order(total="10.90", lines=shop_order()["lines"][:1])
    draft = ok(api("POST", "/imports/orders", {"order": order}), 201)
    again = ok(api("POST", "/imports/orders", {"order": dict(reversed(list(order.items())))}), 201)
    assert again["id"] == draft["id"] and again["replayed"]
    ok(api("POST", f"/imports/{draft['id']}/commit", {"revision": draft["revision"], "base": draft["base"]}))
    for later in (order, {**order, "moments": {**order["moments"], "sent": "2026-11-05"}}, {**order, "site": "kartenturm-beispielshop"}):
        third = ok(api("POST", "/imports/orders", {"order": later}), 201)
        assert third["id"] != draft["id"] and third["order"]["duplicate_of"] and "already recorded" in third["block_reason"]
        assert api("POST", f"/imports/{third['id']}/commit", {"revision": third["revision"], "base": third["base"]}).status_code == 409
        assert third["order"]["new_dates"] == {name: value for name, value in later["moments"].items() if name == "sent"}
        api("DELETE", f"/imports/{third['id']}")


def test_what_is_not_named_stays_open(imports, api):  # noqa: F811
    order = shop_order(total=None, lines=[{"name": "Test Dragon", "code": "TDE"}, {"name": "Test Mage", "rarity": "Common"}])
    del order["shipping"], order["moments"]
    draft = ok(api("POST", "/imports/orders", {"order": order}), 201)
    assert draft["order"]["date"] is None and draft["block_reason"] and "shipping" in " ".join(draft["warnings"]).lower()
    rows = ok(api("GET", f"/imports/{draft['id']}/rows", scope="read"))["rows"]
    assert [(row["status"], row["unit_amount"]) for row in rows] == [("new", None), ("needs_decision", None)]


@pytest.mark.parametrize("wrong", [{"address": "Musterweg 1"}, {"currency": "euro"}, {"shipping": "4,90"}, {"lines": []}, {"moments": {"sent": "05.11.2026"}},
                                   {"site": "Cardmarket"}, {"site": "card-market.com"}])
def test_what_does_not_fit_is_refused(imports, api, wrong):  # noqa: F811
    assert api("POST", "/imports/orders", {"order": shop_order(**wrong)}).status_code == 422


def test_an_agent_sends_an_order_and_later_its_dates(evening):  # noqa: F811
    async def story(use, refused):
        order = shop_order(total="10.90", lines=shop_order()["lines"][:1])
        draft = (await use("import_order", order=order, options={"collection": "main.json"}))["draft"]
        await use("import_save", import_id=draft["id"], revision=draft["revision"], base=draft["base"], request_id="save")
        order["moments"] |= {"sent": "2026-11-05", "arrived": "2026-11-08", "tracking": "LX000000000DE"}
        later = (await use("import_order", order=order))["draft"]
        assert later["order"]["new_dates"].keys() == {"sent", "arrived", "tracking"}
        added = await use("import_add_dates", import_id=later["id"], revision=later["revision"], base=later["base"])
        assert added["dates"]["arrived"] == "2026-11-08" and added["undo"]

    evening.play(story)


# ------------------------------------------------------------------ Cardmarket: fixed rules only


def _own_imports(name, seen):
    """Every module of this project that ``name`` loads, and the names of all others."""
    path = ROOT / (name.replace(".", "/") + ".py")
    if name in seen or not path.exists():
        return
    seen[name] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        found = [alias.name for alias in node.names] if isinstance(node, ast.Import) else [node.module or ""] if isinstance(node, ast.ImportFrom) else []
        seen[name].update(found)


def test_cardmarket_orders_are_read_by_fixed_rules_only(imports, monkeypatch):  # noqa: F811
    """No model, no text recognition and no network: the same document always gives the same lines."""
    seen = {}
    for name in ("src.services.cardmarket_parser", "src.services.import_drafts.reader", "src.services.import_drafts.pdf", "src.services.import_drafts.pdf_child"):
        _own_imports(name, seen)
    used = set().union(*seen.values())
    assert len(seen) == 4 and not [m for m in used if re.search(
        r"torch|onnx|easyocr|doctr|ultralytics|transformers|openai|anthropic|ollama|llm|scanner|vision|requests|httpx|aiohttp|urllib|mcp", m)]

    def no_network(*_args, **_kwargs):
        raise AssertionError("reading an order must not use the network")

    monkeypatch.setattr(socket, "create_connection", no_network)
    monkeypatch.setattr(socket.socket, "connect", no_network)
    source = make_pdf(PURCHASE.splitlines())
    first, second = (read(imports, source, "order.pdf").draft for _ in range(2))
    assert first.rows == second.rows and first.order == second.order and len(first.rows) == 4
    assert reader.CardmarketParser.parse_order(PURCHASE) == reader.CardmarketParser.parse_order(PURCHASE)
