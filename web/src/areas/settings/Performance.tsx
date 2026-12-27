import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { api, take } from "../../api/client";
import { messageOf } from "../../api/errors";
import { useChange } from "../../data/change";
import { Button } from "../../ui/Button";
import { Select } from "../../ui/Field";
import { Loading } from "../../ui/Loading";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { limitWords, memoryQuery, type MemoryMode } from "./data";

const MODES: { value: MemoryMode; label: string }[] = [
  { value: "auto", label: "Auto: on with 6 GB or less" },
  { value: "on", label: "On" },
  { value: "off", label: "Off" },
];

/** Low Memory mode (docs/Memory.md). It takes effect for the next expensive job. */
export function Performance() {
  const { data, error, refetch } = useQuery(memoryQuery);
  const [asked, setAsked] = useState<MemoryMode>();
  const change = useChange({
    send: (body: { mode: MemoryMode }, once) => take(api.PATCH("/api/v1/settings/memory", { body, headers: once })),
    refreshes: ["settings"],
    apply: (cache, saved) => cache.setQueryData(memoryQuery.queryKey, saved),
    onSaved: () => setAsked(undefined),
    onNotSaved: () => setAsked(undefined),
  });
  if (!data) return error ? <Note kind="bad" action={<Button small onClick={() => void refetch()}>Try again</Button>}>{messageOf(error)}</Note> : <Loading lines={2} label="Loading the memory settings" />;
  const mode = asked ?? data.mode;
  return (
    <>
      <p className="settings-text">
        In Low Memory mode at most one expensive background job runs at a time: collecting prices, building values,
        updating the catalog, building the deck indexes, deep deck generation. Normal work is never held up. Such a job
        also waits up to two minutes while the container is short of memory.
      </p>
      <Select
        label="Low Memory mode"
        hint={`Found: ${limitWords(data)}`}
        value={mode}
        disabled={change.busy}
        onChange={({ target }) => {
          setAsked(target.value as MemoryMode);
          change.run({ mode: target.value as MemoryMode });
        }}
      >
        {MODES.map(({ value, label }) => <option key={value} value={value}>{label}</option>)}
      </Select>
      <NotSavedNote change={change} />
      <dl className="settings-facts" aria-label="Memory now">
        <dt>Low Memory mode</dt><dd>{data.low_memory ? "on" : "off"}</dd>
        <dt>Expensive jobs at once</dt><dd>{data.heavy_limit}</dd>
        <dt>Running now</dt><dd>{data.running.length ? data.running.join(", ") : "none"}</dd>
        <dt>Server process</dt><dd>{data.server_mb === null ? "not known on this system" : `${data.server_mb.toLocaleString("en-US")} MB`}</dd>
      </dl>
    </>
  );
}
