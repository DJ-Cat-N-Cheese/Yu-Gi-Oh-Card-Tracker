import { queryOptions, useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { api, take } from "../../api/client";
import { useChange } from "../../data/change";
import { DEVICE, mine, type ScanSession } from "../../data/scan";
import { sizeWords } from "../../data/text";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { Switch } from "../../ui/Field";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Progress } from "../../ui/Progress";
import { say } from "../../ui/say";

const POLL_MS = { downloading: 1_000, loading: 1_000, ready: 10_000, paused: 10_000 } as Partial<Record<string, number>>;

const secondLookQuery = queryOptions({
  queryKey: ["scan", "second-look"],
  queryFn: ({ signal }) => take(api.GET("/api/v1/scan/second-look", { signal })),
  refetchInterval: ({ state }) => POLL_MS[state.data?.state ?? ""] ?? false,
});

const NAME = "Second look at hard cards";

/** A small language model reads what the scanner left open. It is downloaded only after a question. */
export function SecondLook({ settings }: { settings: ScanSession["settings"] }) {
  const { data: look } = useQuery(secondLookQuery);
  const [asks, setAsks] = useState(false);
  const change = useChange({
    send: (on: boolean, once) => take(api.PATCH("/api/v1/scan/session", { params: { query: { device_id: DEVICE } }, body: { second_look: on }, headers: mine(once) })),
    refreshes: ["scan"],
    onSaved: () => setAsks(false),
  });
  const remove = useChange({
    send: (_: undefined, once) => take(api.DELETE("/api/v1/scan/second-look", { headers: once })),
    refreshes: ["scan"],
    onSaved: () => say("Deleted"),
  });
  if (!look) return null;
  const { state, message } = look;
  const size = sizeWords(look.download_bytes);
  const close = () => {
    if (change.busy) return;
    change.dismiss();
    setAsks(false);
  };
  const hint = state === "unavailable" ? message : `Helps with blurred set codes. Needs about ${size} of disk and ${sizeWords(look.memory_bytes)} of memory`;
  return (
    <div className="scan-form">
      <Switch
        label={<>{NAME}<small>{hint}</small></>}
        checked={settings.second_look && state !== "unavailable"}
        disabled={state === "unavailable" || change.busy}
        onChange={({ target }) => (target.checked && !look.downloaded ? setAsks(true) : change.run(target.checked))}
      />
      {state === "downloading" && (
        <>
          <Progress label="Downloading" done={look.done_bytes} total={look.download_bytes} text={`${sizeWords(look.done_bytes)} of ${size}`} />
          <div><Button small busy={change.busy} onClick={() => change.run(false)}>Cancel download</Button></div>
        </>
      )}
      {state === "missing" && (
        <>
          <p className="small">{message ?? "It is not downloaded on this computer."}</p>
          <div><Button small busy={change.busy} onClick={() => change.run(true)}>Download</Button></div>
        </>
      )}
      {(state === "ready" || state === "loading" || state === "paused") && <p className="small">{state === "ready" ? "Ready" : (message ?? "Loading")}</p>}
      {state === "off" && look.on_disk && <div><Button small look="quiet" busy={remove.busy} onClick={() => remove.run(undefined)}>Delete the download</Button></div>}
      {!asks && <NotSavedNote change={change} />}
      <NotSavedNote change={remove} />
      <Dialog
        open={asks}
        onClose={close}
        title="Download the second look?"
        actions={<><Button disabled={change.busy} onClick={close}>Cancel</Button><Button look="main" busy={change.busy} onClick={() => change.run(true)}>Download {size}</Button></>}
      >
        <p>A small language model reads set codes and “1st Edition” again where the scanner is not sure. It runs on this computer, and no picture leaves it. While you scan it needs about {sizeWords(look.memory_bytes)} of memory.</p>
        <NotSavedNote change={change} />
      </Dialog>
    </div>
  );
}
