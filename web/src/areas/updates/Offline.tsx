import { useQuery } from "@tanstack/react-query";

import { api, take } from "../../api/client";
import { messageOf } from "../../api/errors";
import { useChange } from "../../data/change";
import { isRunning, type Job, jobsQuery } from "../../data/jobs";
import { Button } from "../../ui/Button";
import { counted } from "../../ui/Figures";
import { Icon } from "../../ui/Icon";
import { JobStatus } from "../../ui/JobStatus";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { offlineQuery } from "./data";
import { sizeWords, timeNeeded } from "./words";

const number = (count: number) => count.toLocaleString("en-US");

function results({ loaded = 0, without = 0, failed = 0 }: Job["counts"]): string[] {
  return [loaded > 0 && `${number(loaded)} loaded`, without > 0 && `${number(without)} not available`, failed > 0 && `${number(failed)} failed`].filter((one) => one !== false);
}

/** Every picture of the cards and sets, so that all pages are complete without a connection. Only this button starts it. */
export function Offline() {
  const jobs = useQuery(jobsQuery);
  const job = jobs.data?.jobs.find(({ kind }) => kind === "offline_pictures");
  const isBusy = job !== undefined && isRunning(job);
  const { data, error } = useQuery({ ...offlineQuery(job?.ended_at), enabled: !jobs.isPending && !isBusy });
  const start = useChange({ send: (_: null, once) => take(api.POST("/api/v1/images/offline", { headers: once })), refreshes: ["jobs"] });
  const isFull = data !== undefined && data.free_bytes < data.needed_bytes;
  return (
    <section className="updates-offline" aria-labelledby="offline">
      <h2 id="offline">Offline use</h2>
      {!isBusy && (
        <>
          <p className="small">
            {error && !data ? messageOf(error) : !data ? "Counting the pictures" : data.pictures > 0 ? `${counted(data.pictures, "picture")} missing, about ${sizeWords(data.bytes)}. Takes about ${timeNeeded(data.seconds)}.`
              : !data.has_lists ? "The list of cards or sets is not loaded yet." : data.not_available > 0 ? "Everything available is here." : "All pictures are here"}
            {data !== undefined && data.not_available > 0 && ` ${counted(data.not_available, "picture")} not available.`}
            {isFull && ` Not enough space: ${sizeWords(data.needed_bytes)} must be free, ${sizeWords(data.free_bytes)} are.`}
          </p>
          <NotSavedNote change={start} />
          <Button busy={start.busy} disabled={!data || (data.pictures === 0 && data.has_lists) || isFull} onClick={() => start.run(null)}><Icon name="download" />Download everything for offline use</Button>
        </>
      )}
      {job && <JobStatus job={job} results={results} />}
    </section>
  );
}
