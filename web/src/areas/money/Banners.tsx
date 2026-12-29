import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { api, take } from "../../api/client";
import { useChange } from "../../data/change";
import { timeWords } from "../../data/text";
import { say } from "../../ui/say";
import { Button, ButtonLink } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { type Schemas, pendingQuery, statusQuery } from "./data";
import { some } from "./words";

/** Whether the notes above a page are still on their way: its buttons wait for them, or they would be pushed down. */
export function useBannersComing(): boolean {
  const status = useQuery(statusQuery);
  const pending = useQuery(pendingQuery);
  return status.isPending || pending.isPending;
}

/** What has to be looked at before the figures can be trusted. Nothing if everything is right. */
export function Banners({ hasCheck = false }: { hasCheck?: boolean }) {
  const status = useQuery(statusQuery).data;
  const pending = useQuery(pendingQuery).data ?? [];
  const look = !hasCheck && <ButtonLink small to="/money/check">Look at it</ButtonLink>;
  return (
    <>
      {status?.state === "damaged" && <Note kind="bad" action={look}><b>A part of your purchases and sales cannot be read.</b> Nothing new can be saved until this is repaired.</Note>}
      {status?.state === "missing_entries" && <Note kind="warn" action={look}><b>{some(status.missing.length, "entry", "entries")} {status.missing.length === 1 ? "is" : "are"} missing here</b> that the history knows, probably because an older backup was restored.</Note>}
      {status?.state === "newer" && <Note kind="warn">Your purchases were saved by a newer version of OpenYuGi. Update the app to see them. Nothing is lost.</Note>}
      {pending.map((one) => <Pending key={one.id} operation={one} />)}
    </>
  );
}

/** A change that was interrupted, and that only the owner can decide. */
function Pending({ operation }: { operation: Schemas["PendingOperation"] }) {
  const [asks, setAsks] = useState(false);
  const change = useChange({
    send: ({ choice }: { choice: "keep" | "take_back" }) => take(api.POST("/api/v1/operations/{operation_id}/resolve", { params: { path: { operation_id: operation.id } }, body: { choice } })),
    refreshes: ["purchases", "sealed", "collections", "imports"],
    onSaved: () => {
      say("Decided");
      setAsks(false);
    },
  });
  return (
    <>
      <Note kind="warn" action={<Button small onClick={() => setAsks(true)}>Decide</Button>}><b>A change was interrupted:</b> {operation.summary}</Note>
      <Dialog
        open={asks} onClose={() => setAsks(false)} title="Keep this change?"
        actions={<>
          <Button busy={change.busy} onClick={() => change.run({ choice: "take_back" })}>Take it back</Button>
          <Button look="main" busy={change.busy} onClick={() => change.run({ choice: "keep" })}>Keep it</Button>
        </>}
      >
        <p>{operation.summary}, {timeWords(operation.at)}.</p>
        <p className="small">The same cards were changed in the meantime, or the notes about it are damaged, so the app cannot finish it by itself. Keep it: your collection stays as it is now and the entry counts. Take it back: the entry goes, and what is still unchanged in the collection too.</p>
        <NotSavedNote change={change} />
      </Dialog>
    </>
  );
}
