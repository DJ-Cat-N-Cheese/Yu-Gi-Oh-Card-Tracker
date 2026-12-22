import "./JobStatus.css";

import { api, take } from "../api/client";
import { useChange } from "../data/change";
import { isRunning, type Job } from "../data/jobs";
import { timeWords } from "../data/text";
import { Button } from "./Button";
import { NotSavedNote } from "./NotSavedNote";
import { Note } from "./Note";
import { Progress } from "./Progress";

const PAUSED: Record<string, string> = { waiting: "Waiting for its turn", paused: "Paused" };

/**
 * How far a job is, or how it ended. `results` says its numbers in words, e.g. `({ downloaded }) => ["12 pictures"]`;
 * without it the page shows only that the job is done.
 */
export function JobStatus({ job, results }: { job: Job; results?: (counts: Job["counts"]) => string[] }) {
  const cancel = useChange({
    send: (id: string, once) => take(api.POST("/api/v1/jobs/{job_id}/cancel", { params: { path: { job_id: id } }, headers: once })),
    refreshes: ["jobs"],
  });
  const numbers = (results?.(job.counts) ?? []).join(", ");
  if (isRunning(job)) {
    const known = job.total ? `${job.done.toLocaleString("en-US")} of ${job.total.toLocaleString("en-US")}` : undefined;
    const words = PAUSED[job.state] ?? [job.step, known].filter(Boolean).join(", ");
    return (
      <div className="job">
        <Progress label={job.title} done={job.done} total={job.total ?? undefined} text={words || "Started"} />
        {job.can_cancel && <Button small busy={cancel.busy} onClick={() => cancel.run(job.id)}>Stop</Button>}
        <NotSavedNote change={cancel} />
      </div>
    );
  }
  const when = job.ended_at ? ` ${timeWords(job.ended_at)}` : "";
  if (job.state === "failed") return <Note kind="bad">{job.title} failed{when}: {job.error}</Note>;
  return <Note kind={job.state === "done" ? "good" : "plain"}>{job.title} {job.state === "done" ? "finished" : "was stopped"}{when}{numbers && `: ${numbers}`}</Note>;
}
