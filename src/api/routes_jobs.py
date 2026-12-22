"""Work that runs beside the requests (``/api/v1/jobs``), see ``src/services/jobs.py``."""

from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, Field

from src.api.common import ADMIN, _io_bound, make_router, not_found
from src.api.errors import ApiError
from src.services.jobs import OPEN, jobs

router = make_router("jobs")


class JobOut(BaseModel):
    """The last run of one kind of job. The topic `jobs` of the live channel sends the same."""

    id: str = Field(..., description="Also the `correlation_id` of everything the run changed, for the history")
    kind: str
    title: str
    state: Literal["waiting", "running", "paused", "done", "failed", "cancelled"]
    step: Optional[str] = Field(None, description="What it does right now, for people")
    total: Optional[int] = Field(None, description="Null as long as nobody knows")
    done: int
    counts: Dict[str, int] = Field(..., description="Results per kind of result; the names belong to the job")
    can_cancel: bool
    error: Optional[str] = None
    started_at: Optional[str] = None
    ended_at: Optional[str] = None


class JobList(BaseModel):
    jobs: List[JobOut] = Field(..., description="What runs or waits first, then the newest")


@router.get("/jobs", response_model=JobList)
async def list_jobs() -> JobList:
    return JobList(jobs=[JobOut(**run.public()) for run in jobs.list()])


@router.get("/jobs/{job_id}", response_model=JobOut)
async def get_job(job_id: str) -> JobOut:
    run = jobs.get(job_id)
    if run is None:
        raise not_found("This job is not known, or a newer one has taken its place")
    return JobOut(**run.public())


@router.post("/jobs/{job_id}/cancel", response_model=JobOut, dependencies=ADMIN)  # as starting updates and picture runs
async def cancel_job(job_id: str) -> JobOut:
    """Asks the job to end after its present step. What it has saved so far stays. One that has ended stays as it is."""
    run = await _io_bound(jobs.cancel, job_id)
    if run is None:
        raise not_found("This job is not known, or a newer one has taken its place")
    if run.state in OPEN and not run.can_cancel:
        raise ApiError(409, "This job cannot be cancelled.", "not_cancellable")
    return JobOut(**run.public())
