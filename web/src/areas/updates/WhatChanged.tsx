import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";

import { api, take } from "../../api/client";
import { messageOf } from "../../api/errors";
import { cardPicture } from "../../data/addresses";
import { useChange } from "../../data/change";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { counted } from "../../ui/Figures";
import { Fold } from "../../ui/Fold";
import { Icon } from "../../ui/Icon";
import { LoadingRows } from "../../ui/Loading";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { List, Row, Thumb } from "../../ui/Row";
import { say } from "../../ui/say";
import { allChanges, type Change, linesOfBans, linesOfRepair, linesOfUpdate } from "./changes";
import { banListsQuery, catalogQuery, repairsQuery, runsQuery } from "./data";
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

/** Printings without a real rarity: nobody can decide them, so they are no questions. */
function LeftOut() {
  const [open, setOpen] = useState(false);
  const [all, setAll] = useState(false);
  const found = useQuery(catalogQuery).data?.left_out ?? [];
  if (found.length === 0) return null;
  return (
    <>
      <Button small wide look="quiet" onClick={() => setOpen(true)}>{counted(found.length, "printing")} left out, without a rarity</Button>
      <Dialog open={open} onClose={() => setOpen(false)} title="Left out">
        <p className="small">YGOPRODeck has only a number or another text as the rarity. They come by themselves once it is known.</p>
        <List label="Left out">
          {found.slice(0, all ? undefined : PART).map(({ card_id: card, name, set_code, rarity }) => (
            <Row key={`${card}-${set_code}-${rarity}`} before={<Thumb picture={cardPicture(card)} />} title={name} detail={[set_code, rarity && `“${rarity}”`].filter(Boolean).join(" · ")} />
          ))}
        </List>
        {!all && found.length > PART && <Button small wide look="quiet" onClick={() => setAll(true)}>Show all {found.length}</Button>}
      </Dialog>
    </>
  );
}

function Detail({ change, onDone }: { change: Change; onDone: () => void }) {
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
  return (
    <>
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
