import "./priceFiles.css";

import { useQuery } from "@tanstack/react-query";
import { useId } from "react";

import { api, take } from "../../api/client";
import { useChange } from "../../data/change";
import { isRunning, type Job, jobsQuery } from "../../data/jobs";
import { Button } from "../../ui/Button";
import { Icon } from "../../ui/Icon";
import { JobStatus } from "../../ui/JobStatus";
import { NotSavedNote } from "../../ui/NotSavedNote";

const KINDS = ["set_pictures", "set_pictures_yugipedia"];

function results({ loaded = 0, there = 0, without = 0 }: Job["counts"]): string[] {
  const words = { new: loaded, "there already": there, "without a picture": without };
  return Object.entries(words).filter(([, count]) => count > 0).map(([word, count]) => `${count.toLocaleString("en-US")} ${word}`);
}

/** The list of sets with its pictures, and the pictures of Yugipedia in their place. */
export function SetPictures() {
  const title = useId();
  const jobs = useQuery(jobsQuery).data?.jobs.filter(({ kind }) => KINDS.includes(kind)) ?? [];
  const load = useChange({
    send: (source: "ygoprodeck" | "yugipedia", once) => take(api.POST("/api/v1/images/sets", { body: { source }, headers: once })),
    refreshes: ["jobs"],
  });
  const runs = (kind: string) => jobs.some((job) => job.kind === kind && isRunning(job));
  return (
    <section className="updates-sets" aria-labelledby={title}>
      <h3 id={title}>Set pictures</h3>
      <NotSavedNote change={load} />
      <div className="updates-sets-line">
        <Button small busy={load.busy || runs("set_pictures")} onClick={() => load.run("ygoprodeck")}><Icon name="download" />Download missing<span className="sr"> set pictures</span></Button>
        <Button small busy={load.busy || runs("set_pictures_yugipedia")} onClick={() => load.run("yugipedia")}><Icon name="sets" />Use Yugipedia's</Button>
      </div>
      {jobs.map((job) => <JobStatus key={job.kind} job={job} results={results} />)}
    </section>
  );
}
