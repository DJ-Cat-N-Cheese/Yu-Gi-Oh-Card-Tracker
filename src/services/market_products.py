"""TCGplayer's product list, once a week: which product is which printing (number and rarity) or sealed product.

Cardmarket's lists come with its prices every night (``price_collection``); TCGplayer's are one file per set.
Stored as ``data/sources/tcgplayer_products.json.gz``: ``{"products": [[id, set, name, number, rarity], ...],
"sets": {"<id>": name}}``. An interrupted run continues where it stopped.
"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any, Callable, Dict, List, Optional

from src.services.offload import io_bound
from src.services.price_collection import MISSING_GROUPS, SAVE_EVERY, TCGCSV, _check_groups
from src.services.sources import MAX_SHRINK, SourceClient, SourceError, iso
from src.services.update_scheduler import Job

DOCUMENT = "tcgplayer_products"
PARTIAL = "tcgplayer_products_partial"


def product_rows(group: int, results: List[Dict[str, Any]]) -> List[List[Any]]:
    rows = []
    for product in results:
        facts = {e["name"]: e["value"] for e in product.get("extendedData") or []}
        rows.append([int(product["productId"]), group, str(product["name"]), facts.get("Number"), facts.get("Rarity")])
    return rows


class MarketProducts:
    def __init__(self, client: SourceClient):
        self.client = client

    async def tcgplayer(self, progress: Callable[[str], None] = lambda _: None) -> Dict[str, Any]:
        store = self.client.store
        groups = await self.client.download("tcgcsv_groups", TCGCSV + "tcgplayer/2/groups", check=_check_groups)
        if groups is not None:
            await self.client.keep("tcgcsv_groups")
        else:
            groups = await io_bound(store.read, "tcgcsv_groups")
        names = {str(g["groupId"]): g["name"] for g in groups["results"]}
        done: Dict[str, Any] = (await io_bound(store.read, PARTIAL) or {}).get("sets") or {}
        waiting, failed = [g for g in sorted(names, key=int) if g not in done], []

        def save(name: str, document: Any) -> None:
            store.write(name, json.dumps(document, separators=(",", ":")).encode("utf-8"))

        try:
            for n, group in enumerate(waiting, 1):
                rows = await self._group(int(group))
                if rows is None:
                    failed.append(group)
                else:
                    done[group] = rows
                progress(f"{len(names) - len(waiting) + n} of {len(names)} sets")
                if n % SAVE_EVERY == 0:
                    await io_bound(save, PARTIAL, {"sets": done})
        finally:
            await io_bound(save, PARTIAL, {"sets": done})
        if len(failed) > len(names) * MISSING_GROUPS:
            raise SourceError("tcgcsv", f"{len(failed)} of {len(names)} sets have no readable products")
        products = [row for group in done.values() for row in group]
        old = await io_bound(store.read, DOCUMENT)
        if old and len(products) < len(old["products"]) * (1 - MAX_SHRINK):
            await io_bound(save, PARTIAL, {"sets": {}})  # start over next time
            raise SourceError("tcgcsv", f"only {len(products)} products, there were {len(old['products'])}")
        await io_bound(save, DOCUMENT, {"fetched_at": iso(self.client.clock()), "sets": names, "products": products})
        await io_bound(save, PARTIAL, {"sets": {}})
        await self.client.succeeded("tcgcsv")
        return {"products": len(products), "sets": len(done), "failed": failed}

    async def _group(self, group: int) -> Optional[List[List[Any]]]:
        response = await self.client.get(f"{TCGCSV}tcgplayer/2/{group}/products", missing_ok=True)
        if response.status == 404:
            return None
        try:
            return await io_bound(lambda: product_rows(group, json.loads(response.body)["results"]))
        except (ValueError, KeyError, TypeError):
            return None

    def jobs(self) -> List[Job]:
        return [Job("products_tcgplayer", "TCGplayer product list", "tcgcsv", timedelta(days=7), self.tcgplayer)]
