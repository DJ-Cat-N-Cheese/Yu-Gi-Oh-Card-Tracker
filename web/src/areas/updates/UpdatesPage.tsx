import "./updates.css";

import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { api, take } from "../../api/client";
import { messageOf } from "../../api/errors";
import { useChange } from "../../data/change";
import { isRunning, jobsQuery } from "../../data/jobs";
import { useUndoEntry } from "../../data/lastUndo";
import { dayNumber, longDate, today } from "../../data/money";
import { migrationQuery } from "../../data/ownChanges";
import { Button, ButtonLink } from "../../ui/Button";
import { Switch } from "../../ui/Field";
import { counted } from "../../ui/Figures";
import { Fold } from "../../ui/Fold";
import { Icon } from "../../ui/Icon";
import { LoadingRows } from "../../ui/Loading";
import { MenuButton } from "../../ui/Menu";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { OwnChangesNote } from "../../ui/OwnChangesNote";
import { Page } from "../../ui/Page";
import { List, Row } from "../../ui/Row";
import { say } from "../../ui/say";
import { useAddress } from "../../ui/useAddress";
import { useArrived } from "../../ui/useArrived";
import { ByHand } from "./ByHand";
import { allChanges, ONLY_PRICES } from "./changes";
import { banListsQuery, catalogQuery, countOf, LOOK_FOR_PICTURES, picturesQuery, QUESTIONS, questionsQuery, repairQuery, repairsQuery, runsQuery, scansQuery, statusQuery, type UpdateJob, type UpdateStatus } from "./data";
import { Offline } from "./Offline";
import { PriceSpace } from "./PriceSpace";
import { Rates } from "./Rates";
import { RefusedBanLists } from "./RefusedBanLists";
import { WhatChanged } from "./WhatChanged";
import { everyWords, sentence, whenShort } from "./words";

/** Short names; a job that is newer than this page has the server's. */
const TITLES: Record<string, string> = {
  set_lists: "Set lists", catalog: "Cards and printings", prices_cardmarket: "Prices, Cardmarket", exchange_rates: "Exchange rates",
  prices_tcgplayer: "Prices, TCGplayer", products_tcgplayer: "Products, TCGplayer", thin_prices: "Old price files", values: "Values", ban_lists: "Ban lists",
};

export function Component() {
  const { data: status, error, refetch } = useQuery(statusQuery);
  const undo = useUndoEntry();
  const run = useChange({
    send: (jobs: string[] | null, once) => take(api.POST("/api/v1/updates/run", { body: { jobs }, headers: once })),
    refreshes: ["updates", "jobs"],
    onSaved: () => say("Checking now", { brief: true }),
  });
  const isBusy = status?.jobs.some(({ state }) => state === "running" || state === "queued") ?? false;
  return (
    <Page
      title="Updates"
      actions={
        <>
          <Button busy={run.busy || isBusy} disabled={!status} onClick={() => run.run(null)}><Icon name="refresh" />{isBusy ? "Checking" : "Check now"}</Button>
          <MenuButton label="More" entries={[undo]} />
        </>
      }
    >
      <NotSavedNote change={run} />
      {error && !status ? <Note kind="bad" action={<Button small onClick={() => void refetch()}>Try again</Button>}>{messageOf(error)}</Note>
        : !status ? <LoadingRows label="Loading the updates" /> : <Loaded status={status} onRun={(key) => run.run([key])} />}
    </Page>
  );
}

function Loaded({ status, onRun }: { status: UpdateStatus; onRun: (key: string) => void }) {
  // The notes first; then nothing below them moves any more, not even what is folded open.
  const isListPending = useQuery(banListsQuery).isPending;
  const arrived = useArrived(isListPending, useQuery(migrationQuery).isPending, useQuery(questionsQuery).isPending, useQuery(repairQuery).isPending);
  const hasChanges = useArrived(isListPending, useQuery(runsQuery).isPending, useQuery(repairsQuery).isPending, useQuery(catalogQuery).isPending);
  if (!arrived) return <LoadingRows label="Loading the updates" />;
  return (
    <>
      <Summary status={status} />
      <OwnChangesNote />
      <Questions />
      <RefusedBanLists />
      <div className="updates">
        <section aria-labelledby="kept-current">
          <h2 id="kept-current">Kept current</h2>
          <List label="Kept current">{status.jobs.filter(({ key, state }) => key !== "thin_prices" || state !== "off").map((job) => <JobRow key={job.key} job={job} onRun={onRun} />)}<PicturesRow /><OldScansRow /></List>
        </section>
        <section aria-labelledby="sources">
          <h2 id="sources">Sources</h2>
          <List label="Sources">{status.sources.map((source) => <SourceRow key={source.key} source={source} />)}</List>
        </section>
      </div>
      <div>
        {hasChanges ? (
          <>
            <WhatChanged />
            <Fold title="Do it by hand"><ByHand /></Fold>
            <Fold title="Switches"><Switches status={status} /></Fold>
            <RatesFold />
            <Fold title="Price history"><PriceSpace /></Fold>
          </>
        ) : <LoadingRows count={3} />}
      </div>
      {hasChanges && <Offline />}
    </>
  );
}

/** Open and in sight if the address asks for it, as the quick search does. */
function RatesFold() {
  const wanted = useAddress()[0].get("part") === "rates";
  const place = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (wanted) place.current?.scrollIntoView({ block: "start" });
  }, [wanted]);
  return <div ref={place} className="updates-rates-fold"><Fold key={String(wanted)} title="Exchange rates" open={wanted}><Rates /></Fold></div>;
}

/** One line on what does not work, or that all is well. */
function Summary({ status }: { status: UpdateStatus }) {
  if (status.problem) return <Note kind="bad">{status.problem}</Note>;
  if (!status.enabled) return <Note kind="warn">Automatic updates are off.</Note>;
  if (status.other_process) return <Note>Another OpenYuGi with the same data is updating. This one waits.</Note>;
  const failed = status.jobs.filter(({ last_error, state }) => last_error && state !== "off");
  if (failed.length === 0) return null;
  const next = failed.map(({ retry_at }) => retry_at).filter((at) => at !== null && at !== undefined).toSorted()[0];
  // Names with commas in a long chain of "and" cannot be read; the lines below say which they are.
  const which = failed.length > 2 ? `${failed.length} updates` : failed.map(({ key, title }) => TITLES[key] ?? title).join(" and ");
  return <Note kind="warn"><b>Current, except {which}.</b> The old data stays in use.{next && ` Next try: ${whenShort(next)}.`}</Note>;
}

function Questions() {
  const updates = useQuery(questionsQuery);
  const repairs = useQuery(repairQuery);
  const failed = [updates, repairs].find(({ error, data }) => error && !data);
  if (failed) return <Note kind="bad">{messageOf(failed.error)}</Note>;
  const open = (updates.data?.length ?? 0) + countOf(repairs.data?.groups ?? [], false);
  return open > 0 && <Note kind="warn" action={<ButtonLink small to={QUESTIONS}>Answer</ButtonLink>}><b>{counted(open, "question")}</b> about the card database</Note>;
}

function JobRow({ job, onRun }: { job: UpdateJob; onRun: (key: string) => void }) {
  const { key, state, last_success, last_error, progress, retry_at, result } = job;
  const title = TITLES[key] ?? job.title;
  const isBusy = state === "running" || state === "queued";
  const lamp = isBusy ? "busy" : state === "off" ? "off" : last_error ? "warn" : last_success ? "good" : "off";
  return (
    <Row
      before={<span className={`updates-lamp updates-lamp--${lamp}`} aria-hidden="true" />}
      title={title}
      detail={state === "running" ? progress || "Running" : state === "queued" ? "Next" : state === "off" ? "Off" : last_error ? `${last_error}${retry_at ? `. Next try: ${whenShort(retry_at)}` : ""}` : key === "catalog" ? <NewCards /> : key === "ban_lists" && typeof result?.TCG === "string" ? `TCG from ${longDate(result.TCG)}` : everyWords(job.every_hours)}
      figure={<span data-tip={last_success ? "Last time" : undefined}>{last_success ? whenShort(last_success) : "not yet"}</span>}
      actions={state !== "off" && !isBusy && <MenuButton small label={`More for ${title}`} entries={[{ label: "Check now", icon: "refresh", onSelect: () => onRun(key) }]} />}
    />
  );
}

/** The same numbers as under "What changed". */
function NewCards() {
  const runs = useQuery(runsQuery).data;
  const last = runs && allChanges(runs, [])[0];
  return last && !last.isUndone && last.title !== ONLY_PRICES ? `${last.title}, ${whenShort(last.at)}` : "daily";
}

function PicturesRow() {
  const job = useQuery(jobsQuery).data?.jobs.find(({ kind }) => kind === "image_sync");
  const { data } = useQuery(picturesQuery(job?.ended_at));
  const start = useChange({ ...LOOK_FOR_PICTURES, onNotSaved: ({ text }) => say(text, { bad: true }) });
  const isBusy = start.busy || (job !== undefined && isRunning(job));
  const report = data?.report;
  const missing = report ? report.images.files_to_fetch - (report.dry_run ? 0 : (job?.counts.downloaded ?? 0)) : 0;
  const words = isBusy ? [job?.step, job?.total && `${job.done.toLocaleString("en-US")} of ${job.total.toLocaleString("en-US")}`].filter(Boolean).join(", ") || "Running"
    : job?.state === "failed" ? job.error : report ? (missing > 0 ? `${counted(missing, "picture")} missing` : "All here") : "On demand";
  return (
    <Row
      before={<span className={`updates-lamp updates-lamp--${isBusy ? "busy" : job?.state === "failed" ? "warn" : report ? "good" : "off"}`} aria-hidden="true" />}
      title="Card pictures"
      detail={words}
      figure={report?.finished_at ? whenShort(report.finished_at) : "not yet"}
      actions={!isBusy && <MenuButton small label="More for Card pictures" entries={[
        { label: "Check now", icon: "refresh", onSelect: () => start.run({ dry_run: true, high_res: true }) },
        { label: "Download missing", icon: "download", onSelect: () => start.run({ dry_run: false, high_res: true }) },
      ]} />}
    />
  );
}

/** Scans that were made before a scan belonged to a printing. They are matched once, by themselves. */
function OldScansRow() {
  const job = useQuery(jobsQuery).data?.jobs.find(({ kind }) => kind === "scan_match");
  const { data } = useQuery(scansQuery(job?.ended_at));
  const isBusy = job !== undefined && isRunning(job);
  const words = isBusy && job.total ? `${job.done.toLocaleString("en-US")} of ${job.total.toLocaleString("en-US")}` : isBusy ? "Running" : job?.state === "failed" ? job.error
    : !data ? "" : data.all === 0 ? "None" : data.open === 0 ? "All matched to their printing" : `${data.open.toLocaleString("en-US")} of ${data.all.toLocaleString("en-US")} without a printing`;
  return (
    <Row
      before={<span className={`updates-lamp updates-lamp--${isBusy ? "busy" : job?.state === "failed" ? "warn" : data && data.open > 0 ? "warn" : data?.all ? "good" : "off"}`} aria-hidden="true" />}
      title="Old scans"
      detail={words}
      figure={job?.ended_at ? whenShort(job.ended_at) : undefined}
    />
  );
}

function SourceRow({ source }: { source: UpdateStatus["sources"][number] }) {
  const { title, note, on, last_success, last_error, smaller } = source;
  const old = last_success ? dayNumber(today()) - dayNumber(last_success) : undefined;
  return (
    <Row
      before={<span className={`updates-lamp updates-lamp--${!on ? "off" : last_error ? "warn" : last_success ? "good" : "off"}`} aria-hidden="true" />}
      title={title}
      detail={!on ? "Off" : last_error ? sentence(last_error) : smaller && smaller.length > 0 ? `${smaller[0]!.name} is smaller than usual, so the old one stays for now` : note}
      figure={last_success ? (old === 0 ? "today" : whenShort(last_success)) : "not yet"}
    />
  );
}

/** Each one takes effect at once, and is its own way back. */
function Switches({ status }: { status: UpdateStatus }) {
  const [asked, setAsked] = useState<{ name: string; on: boolean }>();
  const change = useChange({
    send: ({ name, on }: { name: string; on: boolean }, once) =>
      take(api.PATCH("/api/v1/updates", { body: name === "enabled" ? { enabled: on } : name === "catalog" ? { catalog: on } : { sources: { [name]: on } }, headers: once })),
    refreshes: ["updates"],
    apply: (client, output) => client.setQueryData(statusQuery.queryKey, output),
    onSaved: () => setAsked(undefined),
    onNotSaved: () => setAsked(undefined),
  });
  const line = (name: string, label: string, on: boolean, disabled = false) => (
    <Switch key={name} label={label} checked={asked?.name === name ? asked.on : on} disabled={disabled} onChange={({ target }) => {
      if (change.busy) return;
      setAsked({ name, on: target.checked });
      change.run({ name, on: target.checked });
    }} />
  );
  return (
    <div className="updates-switches">
      <NotSavedNote change={change} />
      {line("enabled", "Update by itself", status.enabled)}
      {line("catalog", "Cards, printings and rarities", status.catalog, !status.enabled)}
      {status.sources.map(({ key, title, on }) => line(key, title, on, !status.enabled))}
    </div>
  );
}
