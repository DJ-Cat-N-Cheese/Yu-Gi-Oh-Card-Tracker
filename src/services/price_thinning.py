"""Optional job: remove old daily price files whose prices are in the price series. Off unless the owner sets
``updates.thin_prices_after_days``; removed files cannot be fetched again."""

from __future__ import annotations

import os
from datetime import date, datetime, timedelta
from typing import Any, Callable, Dict, List, Optional

from src.services.offload import stoppable
from src.services.price_series import PriceSeries
from src.services.sources import UpdateSettings
from src.services.update_scheduler import Job

LOST = ("The charts, today's values and one file of each month stay. Lost for good: Cardmarket's foil prices and the average "
        "of a single day, and TCGplayer's middle, highest and direct prices. They cannot be downloaded again.")
CHOICE = 365  # days, for the preview while nothing is chosen


class PriceThinning:
    def __init__(self, series: PriceSeries, settings: Optional[UpdateSettings] = None,
                 today: Callable[[], date] = date.today):
        self.series, self.settings, self.today = series, settings or UpdateSettings(), today

    def before(self) -> Optional[str]:
        """Months before the month of this day are thinned. None: keep everything."""
        days = self.settings.get()["thin_prices_after_days"]
        return (self.today() - timedelta(days=days)).isoformat() if days else None

    def due(self, moment: datetime, last: Optional[datetime]) -> bool:
        before = self.before()
        if before is None or (last and moment - last < timedelta(days=1)):
            return False
        return any(self.series.archive.removable(before).values())

    def preview(self, days: int) -> Dict[str, Any]:
        """What removing files older than ``days`` would free now, and what is lost for good."""
        archive = self.series.archive
        files = archive.removable((self.today() - timedelta(days=days)).isoformat())
        size = sum(os.path.getsize(archive.path(source, day)) for source, listed in files.items() for day in listed)
        return {"after_days": days, "files": sum(map(len, files.values())), "frees_bytes": size, "lost_for_good": LOST}

    async def run(self, progress: Callable[[str], None] = lambda _: None) -> Dict[str, Any]:
        before = self.before()
        if before is None:
            return {"removed": 0}
        progress("checking old daily files")
        return await stoppable(self.series.thin, before)

    def jobs(self) -> List[Job]:
        return [Job("thin_prices", "Remove old daily price files", None, timedelta(days=1), self.run, self.due)]
