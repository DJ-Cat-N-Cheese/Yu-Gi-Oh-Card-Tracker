import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { api, take } from "../../api/client";
import { messageOf } from "../../api/errors";
import { cardPicture } from "../../data/addresses";
import { useChange } from "../../data/change";
import type { Library } from "../../data/library";
import { migrationQuery } from "../../data/ownChanges";
import { sayDone, sayWithUndo } from "../../data/undo";
import { BeforeAfter } from "../../ui/BeforeAfter";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { Fold } from "../../ui/Fold";
import { LoadingRows } from "../../ui/Loading";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Empty } from "../../ui/Page";
import { List, Row, Thumb } from "../../ui/Row";
import { say } from "../../ui/say";
import { Segmented } from "../../ui/Segmented";
import { useArrived } from "../../ui/useArrived";
import { VirtualList } from "../../ui/Virtual";
import { alsoGivenUp, deletionsQuery, keptQuery, keptWords, ownQuery, ownWords } from "./data";
import { Unreleased } from "./Unreleased";

const LANGUAGE = "en";

interface Props {
  own: Awaited<ReturnType<NonNullable<typeof ownQuery.queryFn>>> | undefined;
  error: Error | null;
  library: Library;
  to: (open: { card?: number }) => string;
  selected: number | undefined;
}

/** `LOB, was Legend, date, picture`. */
const correctedWords = (code: string | null, was: string | null | undefined, { name, date, picture }: { name?: string | null; date?: string | null; picture?: string | null }): string =>
  [code, name && `was ${was}`, date && "date", picture && "picture"].filter(Boolean).join(", ");

/** Everything that is different from the sources because somebody changed it by hand. */
export function Changed({ own, error, library, to, selected }: Props) {
  const takeBack = useChange({
    send: ({ id }: { id: string; what: string }, once) => take(api.POST("/api/v1/db/edits/{edit_id}/undo", { params: { path: { edit_id: id } }, headers: once })),
    refreshes: ["app"],
    onSaved: (_, { what }) => say(`${what} taken back`),
  });
  if (!own) return error ? <Note kind="bad">{messageOf(error)}</Note> : <LoadingRows label="Loading your changes" />;
  // A deleted own card has no page any more: its line is like that of a deleted set.
  const gone = own.cards.filter((card) => card.undo_id);
  const cards = own.cards.filter((card) => !card.undo_id);
  return (
    <>
      <OldVersion />
      <Unreleased />
      <NotSavedNote change={takeBack} />
      {own.sets.length > 0 && (
        <List label="Changed sets">
          {own.sets.map(({ set, renamed_to, name, corrected, undo_id }, at) => {
            const title = corrected ? (corrected.name ?? name ?? set ?? "Set") : (set ?? "Set");
            const detail = corrected ? correctedWords(set, name, corrected) : renamed_to ? `Now ${renamed_to}` : "Deleted";
            return (
              <Row
                key={`${set}${at}`}
                title={title}
                before={<Thumb icon="sets" />}
                detail={undo_id ? detail : `${detail}. Too long ago to be taken back.`}
                actions={undo_id && <Button small look="quiet" disabled={takeBack.busy} onClick={() => takeBack.run({ id: undo_id, what: title })}>Undo<span className="sr">, {title}: {detail}</span></Button>}
              />
            );
          })}
        </List>
      )}
      {gone.length > 0 && (
        <List label="Deleted cards">
          {gone.map((card) => (
            <Row
              key={card.card_id}
              title={card.name}
              before={<Thumb picture={card.image_id ? cardPicture(card.image_id) : undefined} />}
              detail={ownWords(card)}
              actions={<Button small look="quiet" disabled={takeBack.busy} onClick={() => takeBack.run({ id: card.undo_id!, what: card.name })}>Undo<span className="sr">, {card.name}: {ownWords(card)}</span></Button>}
            />
          ))}
        </List>
      )}
      {cards.length > 0 && (
        <VirtualList
          id="catalog-changed"
          label="Changed cards"
          count={cards.length}
          rowHeight={64}
          render={(row) => {
            const card = cards[row]!;
            const at = library.cardOf.get(card.card_id);
            return (
              <Row
                key={card.card_id}
                title={card.card_id === selected ? <span className="catalog-open">{card.name}<span className="sr"> (open)</span></span> : card.name}
                to={to({ card: card.card_id })}
                before={<Thumb picture={card.image_id ? cardPicture(card.image_id) : at === undefined ? undefined : cardPicture(library.cards.images[at]![0]!)} />}
                detail={ownWords(card)}
              />
            );
          }}
        />
      )}
      {own.cards.length === 0 && own.sets.length === 0 && <Empty icon="check" title="Nothing changed by hand" />}
    </>
  );
}

/** What the first start of this version took over, and what it could not decide. */
function OldVersion() {
  const [open, setOpen] = useState(false);
  const { data: status } = useQuery(migrationQuery);
  const retry = useChange({
    send: (_: null, once) => take(api.POST("/api/v1/db/overlay/migration", { headers: once })),
    refreshes: ["app"],
    onSaved: () => say("Taken over"),
  });
  if (!status?.has_database) return null;
  if (status.status === "running") return <Note>Changes from the old version are being taken over.</Note>;
  if (status.status === "deferred" || status.status === "failed") {
    return (
      <Note kind="warn" action={<Button small busy={retry.busy} onClick={() => retry.run(null)}>Try now</Button>}>
        {status.status === "failed" ? "Changes from the old version could not be taken over." : "Changes from the old version are taken over as soon as YGOPRODeck answers."}
        <NotSavedNote change={retry} />
      </Note>
    );
  }
  const waiting = status.review?.possible_deletions ?? 0;
  if (!status.report_available) return null;
  return (
    <>
      <Note action={<Button small onClick={() => setOpen(true)}>{waiting > 0 ? "Look" : "Show"}</Button>}>
        {waiting > 0 ? `From the old version: ${waiting.toLocaleString("en-US")} may have been deleted on purpose` : "Taken over from the old version"}
      </Note>
      <Dialog open={open} onClose={() => setOpen(false)} title="From the old version" wide><FromOldVersion /></Dialog>
    </>
  );
}

/** The upper part pushes the buttons of the lower one, so both come together. */
function FromOldVersion() {
  const client = useQueryClient();
  const arrived = useArrived(useQuery(deletionsQuery).isPending, useQuery(keptQuery).isPending, useQuery(ownQuery).isPending);
  return arrived ? <><Deletions client={client} /><KeptEdits client={client} /></> : <LoadingRows label="Loading" />;
}

const STATES = { pending: "Open", applied: "Hidden", dismissed: "Kept" } as const;
type State = keyof typeof STATES;
/** What "Hide" would do, or what was done: hidden, or kept as it is. */
const ends = (state: State, what: string) => ({ before: what, after: { pending: "hidden", applied: "hidden", dismissed: "kept" }[state] });
const DONE = { apply: "hidden", dismiss: "kept", undo: "open again" } as const;

function Deletions({ client }: { client: ReturnType<typeof useQueryClient> }) {
  const { data } = useQuery(deletionsQuery);
  const [state, setState] = useState<State>("pending");
  const [picked, setPicked] = useState<ReadonlySet<string>>(new Set());
  const act = useChange({
    send: (body: { action: keyof typeof DONE; ids: string[] }, once) => take(api.POST("/api/v1/db/overlay/migration/possible-deletions", { params: { query: { language: LANGUAGE } }, body, headers: once })),
    refreshes: ["app"],
    onSaved: (saved, { action }) => {
      setPicked(new Set());
      if (!saved) return say("Saved");
      const text = `${saved.changed.toLocaleString("en-US")} ${DONE[action]}`;
      if (action === "undo" || saved.changed === 0) return say(text);
      sayWithUndo(client, text, ["app"], (once) => take(api.POST("/api/v1/db/overlay/migration/possible-deletions", { params: { query: { language: LANGUAGE } }, body: { action: "undo", ids: saved.ids }, headers: once })));
    },
  });
  if (!data) return <LoadingRows label="Loading" />;
  if (data.items.length === 0) return null;
  const rows = data.items.filter((one) => one.state === state);
  const ids = rows.map(({ id }) => id).filter((id) => picked.has(id));
  const isAll = ids.length === rows.length;
  const run = (action: keyof typeof DONE) => act.run({ action, ids });
  return (
    <div className="catalog-form">
      <p className="small">The sources have these, your old card database did not.</p>
      <Segmented label="Show" value={state} onChange={setState} options={(Object.keys(STATES) as State[]).map((value) => ({ value, label: `${STATES[value]} ${(data.states[value] ?? 0).toLocaleString("en-US")}` }))} />
      {rows.length === 0 ? <p>None</p> : (
        <>
          <NotSavedNote change={act} />
          <div className="catalog-actions">
            <Button small look="quiet" onClick={() => setPicked(new Set(isAll ? [] : rows.map(({ id }) => id)))}>{isAll ? "Select none" : `Select all ${rows.length.toLocaleString("en-US")}`}</Button>
            {state === "pending" && <Button small busy={act.busy} disabled={ids.length === 0} onClick={() => run("apply")}>Hide</Button>}
            {state === "pending" && <Button small disabled={ids.length === 0 || act.busy} onClick={() => run("dismiss")}>Keep</Button>}
            {state !== "pending" && <Button small busy={act.busy} onClick={() => act.run({ action: "undo", ids: ids.length > 0 ? ids : rows.map(({ id }) => id) })}>{ids.length > 0 ? `Open ${ids.length.toLocaleString("en-US")} again` : "Open all again"}</Button>}
          </div>
          <div className="catalog-deletions">
            <List label={STATES[state]}>
              {rows.slice(0, SHOWN).map((one) => (
                <Row
                  key={one.id}
                  title={one.name ?? `Card ${one.card_id}`}
                  detail={<BeforeAfter {...ends(state, one.kind === "card" ? `Whole card, ${one.printings?.map(({ set_code }) => set_code).join(", ")}` : [one.set_code, one.set_rarity].filter(Boolean).join(", "))} />}
                  select={{ name: `${one.name}, ${one.set_code ?? "whole card"}`, checked: picked.has(one.id), onChange: (isOn) => setPicked(new Set(isOn ? [...picked, one.id] : [...picked].filter((other) => other !== one.id))) }}
                />
              ))}
            </List>
            {rows.length > SHOWN && <p className="small">The first {SHOWN} are shown.</p>}
          </div>
        </>
      )}
    </div>
  );
}

const KEPT = {
  field_edits: "Your texts and values", custom_cards: "Your own cards", variant_adds: "Added printings", variant_edits: "Changed printings",
  missing_locally: "Was empty, now from the source", variant_deletes: "Deleted printings", card_deletes: "Deleted cards",
} as const;

/** What was taken over by itself, by kind. A value that is only an old one of the source can be given up here. */
function KeptEdits({ client }: { client: ReturnType<typeof useQueryClient> }) {
  const { data } = useQuery(keptQuery);
  const own = useQuery(ownQuery).data?.cards;
  const giveUp = useChange({
    send: ({ card_id }: { card_id: number; name: string }, once) => take(api.DELETE("/api/v1/db/cards/{card_id}/edits", { params: { path: { card_id }, query: { language: LANGUAGE, part: "fields" } }, headers: once })),
    refreshes: ["app"],
    onSaved: (saved, { name }) => sayDone(client, `${name} is as in the source`, { undo_id: saved?.undo_id ?? null }),
  });
  if (!data || data.length === 0) return null;
  return (
    <section className="catalog-kept" aria-label="Taken over">
      <h3>Taken over</h3>
      <NotSavedNote change={giveUp} />
      {(Object.keys(KEPT) as (keyof typeof KEPT)[]).map((kind) => {
        const rows = data.filter((one) => one.kind === kind);
        if (rows.length === 0) return null;
        return (
          <Fold key={kind} title={`${KEPT[kind]} (${rows.length.toLocaleString("en-US")})`}>
            <List label={KEPT[kind]}>
              {rows.slice(0, SHOWN).map((one, at) => {
                const name = one.name ?? `Card ${one.card_id}`;
                const more = kind === "field_edits" && one.is_kept ? alsoGivenUp(one, own) : [];
                return (
                  <Row
                    key={`${one.card_id}-${at}`}
                    title={name}
                    detail={<>{keptWords(one)}{more.length > 0 && <span className="catalog-more">“Use the source” also gives up: {more.join(", ")}</span>}</>}
                    figure={one.is_kept ? undefined : <small>as in the source</small>}
                    actions={kind === "field_edits" && one.is_kept && (
                      <Button small look="quiet" disabled={giveUp.busy} onClick={() => giveUp.run({ card_id: one.card_id, name })}>Use the source<span className="sr">, {name}</span></Button>
                    )}
                  />
                );
              })}
            </List>
            {rows.length > SHOWN && <p className="small">The first {SHOWN} are shown.</p>}
          </Fold>
        );
      })}
    </section>
  );
}

/** The window scrolls by itself, so the list cannot leave out what is not in view. */
const SHOWN = 300;
