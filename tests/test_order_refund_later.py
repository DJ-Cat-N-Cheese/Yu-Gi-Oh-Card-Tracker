"""A refund for copies that did not come, recorded later than the copies. Every order here is invented."""

import pytest

from tests.ledger_helpers import world  # noqa: F401
from tests.test_import_drafts import api, imports  # noqa: F401
from tests.test_ledger_api import ok
from tests.test_old_orders import service  # noqa: F401
from tests.test_order_changes import change, order, stacks  # noqa: F401


@pytest.mark.parametrize("copies,paid", [(1, "6.55"), (2, "3.35")])
def test_the_money_for_a_missing_line_comes_later_and_counts_once(imports, order, api, copies, paid):  # noqa: F811
    def shown():
        entry = ok(api("GET", f"/money/entries/{order}", scope="read"))
        return entry["line_list"][0]
    line = shown()["id"]
    change(api, {"do": "remove", "line": line, "quantity": copies})
    before = stacks(imports)
    assert [(g["reason"], g["copies"], g["amount"]) for g in shown()["gone"]] == [("not_sent", copies, None)]
    back = f"{3.2 * copies:.2f}"
    preview, _ = change(api, {"do": "refund", "line": line, "amount": back})
    assert preview["paid"] == f"{9.75 - 3.2 * copies:.2f}" == paid
    assert sorted((g["reason"], g["copies"], g["amount"]) for g in shown()["gone"]) == [("not_sent", copies, None), ("refund", 0, back)]
    assert shown()["never_came"] == copies and stacks(imports) == before
    refund = ok(api("GET", f"/money/entries/{next(g['entry_id'] for g in shown()['gone'] if g['reason'] == 'refund')}", scope="read"))
    [line] = refund["line_list"]
    assert [(s["lot_id"], s["quantity"]) for s in line["sources"]] == [(f"{order}:{shown()['id']}", 0)]  # so that it can be corrected
    body = {"type": "adjust", "date": "2026-11-12", "lines": [{"id": line["id"], "item": line["item"], "quantity": 0, "amount": "1.00", "reason": "refund",
                                                               "sources": [{"lot": line["sources"][0]["lot_id"], "quantity": 0}]}]}
    ok(api("PUT", f"/money/entries/{refund['id']}", body, revision=refund["revision"]))
    assert ok(api("GET", f"/money/entries/{order}", scope="read"))["refunded"] == "1.00" and shown()["never_came"] == copies
