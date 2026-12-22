import "./updates.css";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { api, take } from "../../api/client";
import { messageOf } from "../../api/errors";
import { useChange } from "../../data/change";
import { useUndoEntry } from "../../data/lastUndo";
import { dayNumber, today } from "../../data/money";
import { Button, ButtonLink } from "../../ui/Button";
import { Switch } from "../../ui/Field";
import { counted } from "../../ui/Figures";
import { Fold } from "../../ui/Fold";
import { Icon } from "../../ui/Icon";
import { LoadingRows } from "../../ui/Loading";
import { MenuButton } from "../../ui/Menu";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Page } from "../../ui/Page";
import { List, Row } from "../../ui/Row";
import { say } from "../../ui/say";
import { ByHand } from "./ByHand";
import { catalogQuery, QUESTIONS, questionsQuery, repairQuery, statusQuery, type UpdateJob, type UpdateStatus } from "./data";
import { PriceSpace } from "./PriceSpace";
import { WhatChanged } from "./WhatChanged";
import { everyWords, whenShort } from "./words";

/** Short names; a job that is newer than this page has the server's. */
const TITLES: Record<string, string> = {
  set_lists: "Set lists", catalog: "Cards and printings", prices_cardmarket: "Prices, Cardmarket", exchange_rates: "Exchange rates",
  prices_tcgplayer: "Prices, TCGplayer", products_tcgplayer: "Products, TCGplayer", thin_prices: "Old price files", values: "Values",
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
  return (
    <>
      <Summary status={status} />
      <Questions />
      <div className="updates">
        <section aria-labelledby="kept-current">
          <h2 id="kept-current">Kept current</h2>
          <List label="Kept current">{status.jobs.filter(({ key, state }) => key !== "thin_prices" || state !== "off").map((job) => <JobRow key={job.key} job={job} onRun={onRun} />)}</List>
        </section>
        <section aria-labelledby="sources">
          <h2 id="sources">Sources</h2>
          <List label="Sources">{status.sources.map((source) => <SourceRow key={source.key} source={source} />)}</List>
        </section>
      </div>
      <div>
        <WhatChanged />
        <Fold title="Do it by hand"><ByHand /></Fold>
        <Fold title="Switches"><Switches status={status} /></Fold>
        <Fold title="Price history"><PriceSpace /></Fold>
      </div>
    </>
  );
}

/** One line on what does not work, or that all is well. */
function Summary({ status }: { status: UpdateStatus }) {
  if (status.problem) return <Note kind="bad">{status.problem}</Note>;
  if (!status.enabled) return <Note kind="warn">Automatic updates are off.</Note>;
  if (status.other_process) return <Note>Another OpenYuGi with the same data is updating. This one waits.</Note>;
  const failed = status.jobs.filter(({ last_error, state }) => last_error && state !== "off");
  if (failed.length === 0) return null;
  const next = failed.map(({ retry_at }) => retry_at).filter((at) => at !== null && at !== undefined).toSorted()[0];
  return <Note kind="warn"><b>Current, except {failed.map(({ key, title }) => TITLES[key] ?? title).join(" and ")}.</b> The old data stays in use.{next && ` Next try: ${whenShort(next)}.`}</Note>;
}

function Questions() {
  const updates = useQuery(questionsQuery);
  const repairs = useQuery(repairQuery);
  const failed = [updates, repairs].find(({ error, data }) => error && !data);
  if (failed) return <Note kind="bad">{messageOf(failed.error)}</Note>;
  const open = (updates.data?.length ?? 0) + (repairs.data?.groups.reduce((sum, { entries }) => sum + entries.length, 0) ?? 0);
  return open > 0 && <Note kind="warn" action={<ButtonLink small to={QUESTIONS}>Answer</ButtonLink>}><b>{counted(open, "question")}</b> about the card database</Note>;
}

function JobRow({ job, onRun }: { job: UpdateJob; onRun: (key: string) => void }) {
  const { key, state, last_success, last_error, progress } = job;
  const title = TITLES[key] ?? job.title;
  const isBusy = state === "running" || state === "queued";
  const lamp = isBusy ? "busy" : state === "off" ? "off" : last_error ? "warn" : last_success ? "good" : "off";
  return (
    <Row
      before={<span className={`updates-lamp updates-lamp--${lamp}`} aria-hidden="true" />}
      title={title}
      detail={state === "running" ? progress || "Running" : state === "queued" ? "Next" : state === "off" ? "Off" : last_error ?? (key === "catalog" ? <NewCards /> : everyWords(job.every_hours))}
      figure={<span data-tip={last_success ? "Last time" : undefined}>{last_success ? whenShort(last_success) : "not yet"}</span>}
      actions={state !== "off" && !isBusy && <MenuButton small label={`More for ${title}`} entries={[{ label: "Check now", icon: "refresh", onSelect: () => onRun(key) }]} />}
    />
  );
}

function NewCards() {
  const last = useQuery(catalogQuery).data?.last_update;
  if (!last || last.undone) return "daily";
  const { cards, printings } = last.counts;
  const news = [cards > 0 && counted(cards, "card"), printings > 0 && counted(printings, "printing")].filter(Boolean).join(", ");
  return news ? `${news} new, ${whenShort(last.at)}` : "daily";
}

function SourceRow({ source }: { source: UpdateStatus["sources"][number] }) {
  const { title, note, on, last_success, last_error, smaller } = source;
  const old = last_success ? dayNumber(today()) - dayNumber(last_success) : undefined;
  return (
    <Row
      before={<span className={`updates-lamp updates-lamp--${!on ? "off" : last_error ? "warn" : last_success ? "good" : "off"}`} aria-hidden="true" />}
      title={title}
      detail={!on ? "Off" : last_error ? last_error : smaller && smaller.length > 0 ? `${smaller[0]!.name} is smaller than usual, so the old one stays for now` : note}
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
