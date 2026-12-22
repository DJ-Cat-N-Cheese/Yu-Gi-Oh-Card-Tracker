"""Profit and loss API: ``/api/v1/ledger/results``, ``/ledger/items/{ref}``, ``/ledger/opening-amount``."""

from __future__ import annotations

from datetime import date as date_type
from typing import List, Literal, Optional, Union

from fastapi import Query
from pydantic import BaseModel, ConfigDict, Field

from src.api.ledger_common import NAMES, IdempotencyKey, _error, call, change_fields, ledger_router
from src.api.ledger_views import ItemResultsOut, MonthOut, OpeningAmountOut, OpeningAmountSaved, OverlapOut, ResultLineOut, ResultsOut, eur
from src.core.persistence import CollectionFile
from src.services import results_service as results
from src.services.ledger.results import GroupBy, ResultLine
from src.services.ledger.service import Amount

router = ledger_router("ledger")
router.dependencies.extend(NAMES)
Collections = Query(None, alias="collection", max_length=200, description="Collection file to count; can be given several times. Default: all")


Sort = Literal["key", "label", "result", "cost", "money_in", "money_out", "realized", "unrealized", "held_cost", "held_value"]


@router.get("/ledger/results", response_model=ResultsOut)
async def get_results(group_by: GroupBy = "total", since: Optional[date_type] = Query(None, alias="from"),
                      until: Optional[date_type] = Query(None, alias="to"), q: str = Query("", max_length=200),
                      sort: Sort = "label", direction: Literal["asc", "desc"] = "asc",
                      limit: int = Query(200, ge=1, le=5000), offset: int = Query(0, ge=0),
                      collection: Optional[List[CollectionFile]] = Collections,
                      held_only: bool = Query(False, description="Only the cards held today, without money, sealed products and the past")) -> ResultsOut:
    """Bought, sold, opened and held, with the result.

    `from` and `to` (both included) choose what came in and went out; what is held is always as of today.
    Lines always add up to `totals`. `group_by=month` has one more line, `today`, for what is held.
    `product` puts cards under the product they came out of, `opening` under the single opened copy.
    """
    if since and until and since > until:
        raise _error(422, "invalid", "`from` is after `to`")
    found = await call(results.results_service.results, group_by, since=since and since.isoformat(),
                       until=until and until.isoformat(), query=q, collections=collection, held_only=held_only)

    def value(line: ResultLine) -> Union[int, str, None]:
        return line.key if sort == "key" else line.label.lower() if sort == "label" \
            else line.result if sort == "result" else line.money[sort]

    lines = sorted(found.lines, key=lambda line: line.key)
    known = [line for line in lines if value(line) is not None]
    known.sort(key=value, reverse=direction == "desc")
    lines = known + [line for line in lines if value(line) is None]  # unknown comes last either way
    return ResultsOut(as_of=found.day, prices_from=found.prices_from, prices_to=found.prices_to, price_rule=found.price_rule, totals=ResultLineOut.of(found.totals), total=len(lines),
                      lines=[ResultLineOut.of(line) for line in lines[offset:offset + limit]], notes=found.notes,
                      collections=found.collections, overlaps=[OverlapOut.of(one) for one in found.overlaps],
                      timeline=[MonthOut(month=m.month, money_in=eur(m.money_in), money_out=eur(m.money_out),
                                         realized=eur(m.realized), net_so_far=eur(m.net_so_far)) for m in found.months])


@router.get("/ledger/items/{ref:path}", response_model=ItemResultsOut)
async def get_item_results(ref: str, collection: Optional[List[CollectionFile]] = Collections) -> ItemResultsOut:
    """What one item cost and brought in: `card:<card_id>/<variant_id>`, `card:<card_id>` for every
    printing, or `sealed:<product_id>`. An item without any record answers with empty lists."""
    def work() -> ItemResultsOut:
        return ItemResultsOut.of(ref, results.results_service.item(*results.find_item(ref), collection))

    return await call(work)


class OpeningAmountInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    amount: Amount = Field(description="EUR for all copies together")
    date: date_type = Field(description="From when on these copies count as owned; earlier sales cannot use them")
    collections: Optional[List[CollectionFile]] = Field(None, min_length=1, max_length=200, description="Files whose cards are meant; default: all")
    preview: bool = Field(True, description="Only show what each copy would get")
    token: Optional[str] = Field(None, description="From the preview: refuse if anything changed since")


@router.post("/ledger/opening-amount", response_model=Union[OpeningAmountSaved, OpeningAmountOut])
async def share_opening_amount(data: OpeningAmountInput, key: Optional[str] = IdempotencyKey) -> Union[OpeningAmountSaved, OpeningAmountOut]:
    """Share one amount by today's value over all copies without a known cost. Saved shares are marked `estimated`."""
    day = data.date.isoformat()
    if data.preview:
        return OpeningAmountOut.of(await call(results.results_service.opening_amount, data.amount, day, data.collections))
    done = await call(results.results_service.record_opening_amount, data.amount, day, token=data.token, request_id=key,
                      collections=data.collections)
    return OpeningAmountSaved(**change_fields(done), **{k: done.result[k] for k in ("transaction_ids", "copies", "copies_left_out")})
