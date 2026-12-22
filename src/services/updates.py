"""The app's automatic updates: which jobs exist and in which order. Works in any asyncio process:

    app.add_event_handler("startup", update_scheduler.start)
    app.add_event_handler("shutdown", update_scheduler.stop)

They have their own schedule (``/api/v1/updates``); what they do right now is also in ``/api/v1/jobs``.
"""

from typing import Any, Dict

from src.services.jobs import JobRun, jobs
from src.services.price_collection import PriceArchive, PriceCollection
from src.services.sources import SourceClient
from src.services.update_scheduler import UpdateScheduler

_runs: Dict[str, JobRun] = {}


def _tell_jobs(news: Dict[str, Any]) -> None:
    key = news["key"]
    if key not in _runs:
        _runs[key] = jobs.begin(f"update_{key}", news["title"])
    run = _runs[key]
    if news["state"] == "running":
        run.step = news["progress"] or None
        jobs.tell(run)
        return
    del _runs[key]
    numbers = {name: value for name, value in (news["result"] or {}).items() if isinstance(value, int) and not isinstance(value, bool)}
    run.counts.update(numbers)
    jobs.end(run, news["state"], news["error"])


price_archive = PriceArchive()
update_scheduler = UpdateScheduler(PriceCollection(SourceClient(), price_archive).jobs(), listener=_tell_jobs)
