import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";

import { api, take } from "../../api/client";
import { messageOf } from "../../api/errors";
import { cardPicture } from "../../data/addresses";
import { useChange } from "../../data/change";
import { sayWithUndo } from "../../data/undo";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { Select } from "../../ui/Field";
import { counted } from "../../ui/Figures";
import { Fold } from "../../ui/Fold";
import { Icon } from "../../ui/Icon";
import { LoadingRows } from "../../ui/Loading";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { List, Row, Thumb } from "../../ui/Row";
import { say } from "../../ui/say";
import { allChanges, type Change, linesOfBans, linesOfRepair, linesOfUpdate } from "./changes";
import { leftOutWhat, leftOutWhy } from "./leftOut";
import { banListsQuery, catalogQuery, leftOutQuery, repairsQuery, runsQuery } from "./data";
import { whenShort } from "./words";

const FIRST = 10;
const PART = 100;

/** Every update and every correction, each with everything it did and with Undo. */
export function WhatChanged() {
  const runs = useQuery(runsQuery);
  const repairs = useQuery(repairsQuery);
  const bans = useQuery(banListsQuery);
  const [all, setAll] = useState(false);
  const [open, setOpen] = useState<Change>();
  const changes = useMemo(() => (runs.data && repairs.data && bans.data ? allChanges(runs.data, repairs.data, bans.data.changes) : undefined), [runs.data, repairs.data, bans.data]);
  const failed = [runs, repairs, bans].find(({ data, error }) => error && !data);
  return (
    <Fold title="What changed" open>
      {failed ? <Note kind="bad" action={<Button small onClick={() => void failed.refetch()}>Try again</Button>}>{messageOf(failed.error)}</Note>
        : !changes ? <LoadingRows count={3} />
          : changes.length === 0 ? <p className="small">Nothing yet.</p> : (
            <>
              <List label="What changed">
                {changes.slice(0, all ? undefined : FIRST).map((change) => (
                  <Row
                    key={change.id}
                    before={<Icon name={change.what === "repair" ? "check" : "refresh"} />}
                    title={change.title}
                    detail={change.isUndone ? "Undone" : change.kept > 0 ? `Undone, except ${counted(change.kept, "entry")}` : change.since ?? (change.what === "repair" ? "Correction" : change.parts.length > 1 ? `Update, ${change.parts.length} languages` : "Update")}
                    figure={whenShort(change.at)}
                    onOpen={() => setOpen(change)}
                  />
                ))}
              </List>
              <LeftOut />
              {!all && changes.length > FIRST && <Button small wide look="quiet" onClick={() => setAll(true)}>Show all {changes.length}</Button>}
            </>
          )}
      <Dialog open={open !== undefined} onClose={() => setOpen(undefined)} title={open?.title ?? ""} wide>
        {open && <Detail change={open} onDone={() => setOpen(undefined)} />}
      </Dialog>
    </Fold>
  );
}

/** What the sources have and the catalog did not take over. Nothing to decide, so these are no questions. */
function LeftOut() {
  const [open, setOpen] = useState(false);
  const count = useQuery(catalogQuery).data?.left_out ?? 0;
  if (count === 0) return null;
  return (
    <>
      <Button small wide look="quiet" onClick={() => setOpen(true)}>{count.toLocaleString("en-US")} not taken over</Button>
      <Dialog open={open} onClose={() => setOpen(false)} title="Not taken over"><LeftOutList /></Dialog>
    </>
  );
}

const WHY = { announced: "Not released yet", not_confirmed: "Not confirmed", own_change: "Your change stays", no_rarity: "No rarity" } as const;

function LeftOutList() {
  const { data, error, refetch } = useQuery(leftOutQuery);
  const [why, setWhy] = useState<keyof typeof WHY | "">("");
  const [count, setCount] = useState(PART);
  if (error && !data) return <Note kind="bad" action={<Button small onClick={() => void refetch()}>Try again</Button>}>{messageOf(error)}</Note>;
  if (!data) return <LoadingRows count={3} />;
  const kinds = (Object.keys(WHY) as (keyof typeof WHY)[]).filter((one) => data.counts[one]);
  const shown = data.items.filter((one) => why === "" || one.why === why);
  return (
    <>
      {kinds.length > 1 && (
        <Select label="Why" value={why} onChange={({ target }) => { setWhy(target.value as typeof why); setCount(PART); }}>
          <option value="">All ({data.items.length.toLocaleString("en-US")})</option>
          {kinds.map((one) => <option key={one} value={one}>{WHY[one]} ({data.counts[one]!.toLocaleString("en-US")})</option>)}
        </Select>
      )}
      <List label="Not taken over">
        {shown.slice(0, count).map((one, at) => (
          <Row
            key={`${one.why}-${one.card_id}-${one.set_code}-${one.rarity}-${one.field}-${at}`}
            before={<Thumb picture={one.card_id ? cardPicture(one.card_id) : undefined} />}
            title={one.name}
            detail={<><span className="updates-change-line">{leftOutWhat(one)}</span><span className="updates-change-line">{leftOutWhy(one)}</span></>}
          />
        ))}
      </List>
      {shown.length > count && <Button small wide look="quiet" onClick={() => setCount(count + PART)}>Show {Math.min(PART, shown.length - count)} more</Button>}
    </>
  );
}

function Detail({ change, onDone }: { change: Change; onDone: () => void }) {
  const client = useQueryClient();
  const { id, parts, what, isUndone } = change;
  const { data, error, refetch, hasNextPage, fetchNextPage, isFetchingNextPage } = useInfiniteQuery({
    queryKey: ["updates", "detail", what, id],
    initialPageParam: { part: 0, offset: 0 },
    queryFn: async ({ signal, pageParam: { part, offset } }) => {
      const query = { offset, limit: PART };
      if (what === "bans") {
        const { items, total } = await take(api.GET("/api/v1/updates/ban-lists/{list_id}", { params: { path: { list_id: id }, query }, signal }));
        return { lines: linesOfBans(items), total };
      }
      if (what === "repair") {
        const { changes, total } = await take(api.GET("/api/v1/updates/catalog/repairs/{repair_id}", { params: { path: { repair_id: id }, query }, signal }));
        return { lines: linesOfRepair(changes), total };
      }
      const { id: run, language } = parts[part]!;
      const { changes, total } = await take(api.GET("/api/v1/updates/catalog/runs/{update_id}", { params: { path: { update_id: run }, query }, signal }));
      return { lines: linesOfUpdate(changes, language), total };
    },
    getNextPageParam: ({ total }, _, { part, offset }) => (offset + PART < total ? { part, offset: offset + PART } : part + 1 < parts.length ? { part: part + 1, offset: 0 } : undefined),
  });
  const undo = useChange({
    send: async (_: { undo: string }, once): Promise<{ kept: readonly { reason: string }[] }> =>
      what === "bans" ? take(api.POST("/api/v1/updates/ban-lists/{list_id}/undo", { params: { path: { list_id: id } }, headers: once })).then(() => ({ kept: [] }))
        : what === "repair"
        ? take(api.POST("/api/v1/updates/catalog/repairs/{repair_id}/undo", { params: { path: { repair_id: id } }, headers: once }))
        : take(api.POST("/api/v1/updates/catalog/runs/{update_id}/undo", { params: { path: { update_id: id } }, headers: once })),
    refreshes: ["updates", "app", "collections", "decks"],
    onSaved: (output) => {
      if (output && output.kept.length > 0) say(`Undone, except ${counted(output.kept.length, "entry")}: ${output.kept[0]!.reason}`);
      else say("Undone", { brief: true });
      onDone();
    },
  });
  const useAgain = useChange({
    send: (_: { again: string }, once) => take(api.POST("/api/v1/updates/ban-lists/{list_id}/take-over", { params: { path: { list_id: id } }, body: {}, headers: once })),
    refreshes: ["updates", "app", "collections", "decks"],
    onSaved: (output) => {
      if (output) sayWithUndo(client, "The list is used again", ["updates", "app", "decks"], (more) => take(api.POST("/api/v1/updates/ban-lists/{list_id}/undo", { params: { path: { list_id: output.undo_id } }, headers: more })));
      onDone();
    },
  });
  return (
    <>
      <NotSavedNote change={useAgain} />
      {isUndone && what === "bans" && (
        <div className="updates-by-hand-line">
          <Button small busy={useAgain.busy} onClick={() => useAgain.run({ again: id })}><Icon name="refresh" />Use again</Button>
        </div>
      )}
      <NotSavedNote change={{ ...undo, problem: undo.problem && { ...undo.problem, text: undo.problem.text.replace("Not saved", "Not undone") } }} />
      {!isUndone && (
        <div className="updates-by-hand-line">
          <Button small busy={undo.busy} onClick={() => undo.run({ undo: id })}><Icon name="undo" />Undo</Button>
          <span className="small" role="status">{undo.busy ? "Undoing. This can take a minute." : what === "bans" ? "The list before comes back. This one does not return by itself." : `What is in use or was changed since stays. ${what === "repair" ? "These corrections" : "These changes"} will not come back.`}</span>
        </div>
      )}
      {error && !data ? <Note kind="bad" action={<Button small onClick={() => void refetch()}>Try again</Button>}>{messageOf(error)}</Note> : !data ? <LoadingRows count={4} /> : (
        <List label="Changes">
          {data.pages.flatMap(({ lines }, page) => lines.map(({ key, card, name, detail, before, after }) => (
            <Row
              key={`${page}-${key}`}
              before={<Thumb picture={cardPicture(card)} />}
              title={name}
              detail={<span className="updates-change-line">{detail}{after !== undefined && <span><span className="updates-changes-before">{before}</span> → {after}</span>}</span>}
            />
          )))}
        </List>
      )}
      {hasNextPage && <Button small wide look="quiet" busy={isFetchingNextPage} onClick={() => void fetchNextPage()}>Show more</Button>}
    </>
  );
}
