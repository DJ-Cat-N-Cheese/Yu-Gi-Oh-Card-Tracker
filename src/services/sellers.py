"""Sellers: who the orders are from, and what is known about them. Only the name on the order, never an address.

Every name on an order is a seller of its own, per platform. Names that differ only in spelling are offered for joining;
nothing is joined by itself. What somebody said about two names is a record of the ledger, so it can be undone; the orders
keep the name that they were recorded with.
"""

from __future__ import annotations

import hashlib
import re
import statistics
import unicodedata
from collections import defaultdict
from contextlib import nullcontext
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

from pydantic import BaseModel, ConfigDict

from src.services import operations
from src.services.ledger.service import ConflictError, Draft, LedgerService, NotFoundError, Outcome
from src.services.order_times import days_in_transit, days_until_sent

if TYPE_CHECKING:
    from src.services.money_entries import Entry

KIND = "seller"


def plain_name(name: str) -> str:
    """The same for "Karten-Haus" and "kartenhaus": only letters and digits. An idea of who could be the same, no proof."""
    folded = unicodedata.normalize("NFKD", name).casefold()
    return re.sub(r"[\W_]+", "", "".join(c for c in folded if not unicodedata.combining(c))) or name.strip()


def same_seller(one: str, other: str) -> bool:
    return plain_name(one) == plain_name(other)


def seller_id(platform: str, name: str) -> str:
    return "sl-" + hashlib.sha256(f"{_platform(platform)}\0{name.strip()}".encode()).hexdigest()[:12]


def same_site(one: str, other: str) -> bool:
    return _platform(one) == _platform(other)


def _platform(name: str) -> str:
    return re.sub(r"[\s_-]+", "", name.casefold())


class Said(BaseModel):
    """What somebody said about these names: one seller, or not the same although they look alike."""

    model_config = ConfigDict(extra="forbid")

    platform: str
    names: List[str]
    same: bool
    shown: Optional[str] = None  # which of them is shown


@dataclass
class Seller:
    id: str
    platform: str
    name: str
    names: List[str]  # as written on the orders
    orders: List["Entry"] = field(default_factory=list)

    @property
    def copies(self) -> int:
        return sum(entry.copies for entry in self.orders)

    @property
    def spent(self) -> Dict[str, Tuple[int, int]]:
        """Per currency: what is known, less what came back, and how many orders have a price that is not known."""
        out: Dict[str, Tuple[int, int]] = {}
        for entry in self.orders:
            known, missing = out.get(entry.currency, (0, 0))
            out[entry.currency] = known + (entry.known if entry.total is None else entry.total), missing + (entry.total is None)
            for one in (one for line in entry.lines for one in line.gone if one.amount):
                known, missing = out.get(one.currency, (0, 0))
                out[one.currency] = known - one.amount, missing
        return out

    @property
    def days(self) -> List[str]:
        return sorted(entry.date for entry in self.orders if entry.date)

    @property
    def not_received(self) -> int:
        """Copies that are missing, were not sent or were cancelled, with or without money back, or for which something else came."""
        return sum(entry.changes.replaced + sum(line.never_came for line in entry.lines) for entry in self.orders)

    @property
    def on_the_way(self) -> int:
        return sum(line.expected for entry in self.orders for line in entry.lines)

    def usual(self, step: str) -> Tuple[Optional[int], int]:
        """The usual days (the median: one lost parcel does not change it), and from how many orders."""
        count = days_until_sent if step == "sent" else days_in_transit
        known = [days for days in (count(entry.moments) for entry in self.orders) if days is not None]
        return (int(statistics.median(known) + 0.5) if known else None), len(known)


@dataclass
class SellerList:
    sellers: List[Seller]  # the last order first
    alike: List[List[Seller]]  # could be the same; a person decides
    without_name: int  # orders


def _joined(said: Dict[str, Said]) -> Dict[Tuple[str, str], str]:
    """(platform, name) -> the name that is shown for it."""
    return {(one.platform, name): one.shown or min(one.names) for one in said.values() if one.same for name in one.names}


def list_sellers(entries: Sequence["Entry"], said: Dict[str, Said]) -> SellerList:
    joined, without = _joined(said), 0
    found: Dict[Tuple[str, str], Seller] = {}
    for entry in entries:
        if entry.type != "buy" or not entry.counted:
            continue
        name = entry.counterparty.strip()
        if not name:
            without += 1
            continue
        platform = _platform(entry.platform)
        shown = joined.get((platform, name), name)
        seller = found.setdefault((platform, shown), Seller(seller_id(platform, shown), entry.platform, shown, []))
        seller.orders.append(entry)
        if name not in seller.names:
            seller.names = sorted([*seller.names, name])
    sellers = sorted(found.values(), key=lambda s: s.name.casefold())
    sellers.sort(key=lambda s: s.days[-1] if s.days else "", reverse=True)
    return SellerList(sellers, _alike(sellers, said), without)


def _alike(sellers: Sequence[Seller], said: Dict[str, Said]) -> List[List[Seller]]:
    apart = {(one.platform, frozenset((a, b))) for one in said.values() if not one.same for a in one.names for b in one.names if a != b}

    def different(one: Seller, other: Seller) -> bool:
        return any((_platform(one.platform), frozenset((a, b))) in apart for a in one.names for b in other.names)

    groups: Dict[Tuple[str, str], List[Seller]] = defaultdict(list)
    for seller in sellers:
        for plain in {plain_name(name) for name in seller.names}:
            groups[_platform(seller.platform), plain].append(seller)
    out: Dict[Tuple[str, ...], List[Seller]] = {}
    for group in groups.values():
        rest = [s for s in group if any(other is not s and not different(s, other) for other in group)]
        if len(rest) > 1:
            out.setdefault(tuple(sorted(s.id for s in rest)), sorted(rest, key=lambda s: (-len(s.orders), s.name)))
    return list(out.values())


class Sellers:
    def __init__(self, entries: Any) -> None:
        """``entries``: the ``MoneyEntries``, whose orders these are."""
        self.entries = entries
        self.ledger: LedgerService = entries.ledger

    def list(self) -> SellerList:
        return list_sellers(self.entries._all()[0], self.ledger.records(KIND, Said))

    def names(self, wanted: str) -> Tuple[str, Set[str]]:
        """Platform and names of a seller."""
        seller = self.get(wanted)
        return _platform(seller.platform), set(seller.names)

    def get(self, wanted: str) -> Seller:
        """Also by the id that one of the joined names had before."""
        for seller in self.list().sellers:
            if wanted == seller.id or any(seller_id(seller.platform, name) == wanted for name in seller.names):
                return seller
        raise NotFoundError(f"seller {wanted} not found")

    def join(self, ids: Sequence[str], shown: Optional[str] = None, *, request_id: Optional[str] = None) -> Outcome:
        """These are one seller, called ``shown``, or as the one with the most orders."""
        def change(draft: Draft) -> Dict[str, Any]:
            sellers = self._several(ids)
            platform, names = _platform(sellers[0].platform), {name for seller in sellers for name in seller.names}
            name = shown or max(sellers, key=lambda s: len(s.orders)).name
            if name not in names:
                raise ValueError("the name must be one of those on the orders")
            for key, one in list(draft.all(KIND, Said).items()):
                if one.platform != platform or not set(one.names) & names:
                    continue
                if one.same:
                    names |= set(one.names)
                    draft.remove(KIND, key)
                elif len(set(one.names) & names) > 1:  # they changed their mind
                    draft.remove(KIND, key)
            draft.put(KIND, seller_id(platform, name), Said(platform=platform, names=sorted(names), same=True, shown=name))
            return {"id": seller_id(platform, name), "name": name}

        return self._say("join sellers", change, summary=lambda r: f"Joined the names of the seller {r['name']}", request_id=request_id,
                         payload=[sorted(ids), shown], entity="seller")

    def apart(self, ids: Sequence[str], *, request_id: Optional[str] = None) -> Outcome:
        """These are not the same, although they are written alike: they are not offered again."""
        def change(draft: Draft) -> Dict[str, Any]:
            sellers = self._several(ids)
            platform, names = _platform(sellers[0].platform), sorted(seller.name for seller in sellers)
            draft.put(KIND, "not-" + seller_id(platform, "\0".join(names)), Said(platform=platform, names=names, same=False))
            return {"id": sellers[0].id, "name": sellers[0].name}

        return self._say("different sellers", change, summary=lambda r: f"{r['name']} and another name are different sellers",
                         request_id=request_id, payload=sorted(ids), entity="seller")

    def separate(self, wanted: str, *, request_id: Optional[str] = None) -> Outcome:
        """Take a join apart again. Its names are then offered once more."""
        def change(draft: Draft) -> Dict[str, Any]:
            seller = self.get(wanted)
            keys = [key for key, one in draft.all(KIND, Said).items()
                    if one.same and one.platform == _platform(seller.platform) and set(one.names) & set(seller.names)]
            if not keys:
                raise ConflictError("this seller is not joined from several names", seller.id)
            for key in keys:
                draft.remove(KIND, key)
            return {"id": seller.id, "name": seller.name}

        return self._say("separate sellers", change, summary=lambda r: f"Separated the names of the seller {r['name']}",
                         request_id=request_id, payload=wanted, entity="seller")

    def _say(self, action: str, change: Callable[[Draft], Dict[str, Any]], **more: Any) -> Outcome:
        """The orders read the operations: their lock comes before that of the journal, see ``file_locks.py``."""
        combined = operations.operations
        with combined.reading() if combined.ledger is self.ledger else nullcontext():
            return self.ledger.run(action, change, **more)

    def _several(self, ids: Sequence[str]) -> List[Seller]:
        sellers = list({seller.id: seller for seller in map(self.get, ids)}.values())
        if len(sellers) < 2:
            raise ValueError("name at least two different sellers")
        if len({_platform(seller.platform) for seller in sellers}) > 1:
            raise ValueError("sellers of different sites stay apart")
        return sellers
