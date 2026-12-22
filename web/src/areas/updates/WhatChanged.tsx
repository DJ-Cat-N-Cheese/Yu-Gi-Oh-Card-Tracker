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
import { allChanges, type Change, linesOfRepair, linesOfUpdate } from "./changes";
import { repairsQuery, runsQuery } from "./data";
import { whenShort } from "./words";

const FIRST = 10;
const PART = 100;

/** Every update and every correction, each with everything it did and with Undo. */
export function WhatChanged() {
  const runs = useQuery(runsQuery);
  const repairs = useQuery(repairsQuery);
  const [all, setAll] = useState(false);
  const [open, setOpen] = useState<Change>();
  const changes = useMemo(() => (runs.data && repairs.data ? allChanges(runs.data, repairs.data) : undefined), [runs.data, repairs.data]);
  const failed = [runs, repairs].find(({ data, error }) => error && !data);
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
                    detail={change.isUndone ? "Undone" : change.kept > 0 ? `Undone, except ${counted(change.kept, "entry")}` : change.what === "repair" ? "Correction" : "Update"}
                    figure={whenShort(change.at)}
                    onOpen={() => setOpen(change)}
                  />
                ))}
              </List>
              {!all && changes.length > FIRST && <Button small wide look="quiet" onClick={() => setAll(true)}>Show all {changes.length}</Button>}
            </>
          )}
      <Dialog open={open !== undefined} onClose={() => setOpen(undefined)} title={open?.title ?? ""} wide>
        {open && <Detail change={open} onDone={() => setOpen(undefined)} />}
      </Dialog>
    </Fold>
  );
}

function Detail({ change, onDone }: { change: Change; onDone: () => void }) {
  const { id, what, isUndone } = change;
  const { data, error, refetch, hasNextPage, fetchNextPage, isFetchingNextPage } = useInfiniteQuery({
    queryKey: ["updates", "detail", what, id],
    initialPageParam: 0,
    queryFn: async ({ signal, pageParam }) => {
      const query = { offset: pageParam, limit: PART };
      if (what === "repair") {
        const { changes, total } = await take(api.GET("/api/v1/updates/catalog/repairs/{repair_id}", { params: { path: { repair_id: id }, query }, signal }));
        return { lines: linesOfRepair(changes), total };
      }
      const { changes, total } = await take(api.GET("/api/v1/updates/catalog/runs/{update_id}", { params: { path: { update_id: id }, query }, signal }));
      return { lines: linesOfUpdate(changes), total };
    },
    getNextPageParam: ({ total }, pages) => (pages.length * PART < total ? pages.length * PART : undefined),
  });
  const undo = useChange({
    send: async (_: { undo: string }, once): Promise<{ kept: readonly { reason: string }[] }> =>
      what === "repair"
        ? take(api.POST("/api/v1/updates/catalog/repairs/{repair_id}/undo", { params: { path: { repair_id: id } }, headers: once }))
        : take(api.POST("/api/v1/updates/catalog/runs/{update_id}/undo", { params: { path: { update_id: id } }, headers: once })),
    refreshes: ["updates", "app", "collections"],
    onSaved: (output) => {
      if (output && output.kept.length > 0) say(`Undone, except ${counted(output.kept.length, "entry")}: ${output.kept[0]!.reason}`);
      else say("Undone", { brief: true });
      onDone();
    },
  });
  return (
    <>
      <NotSavedNote change={undo} />
      {!isUndone && (
        <div className="updates-by-hand-line">
          <Button small busy={undo.busy} onClick={() => undo.run({ undo: id })}><Icon name="undo" />Undo</Button>
          <span className="small">What is in use or was changed since stays.</span>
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
