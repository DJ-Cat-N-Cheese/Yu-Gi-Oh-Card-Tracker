import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { api, take } from "../../api/client";
import { messageOf } from "../../api/errors";
import type { components } from "../../api/schema";
import { cardPicture } from "../../data/addresses";
import { useChange } from "../../data/change";
import { Button } from "../../ui/Button";
import { Fold } from "../../ui/Fold";
import { LargePicture } from "../../ui/LargePicture";
import { LoadingRows } from "../../ui/Loading";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { List, Row, Thumb } from "../../ui/Row";
import { ConnectDialog, sayDecided, unlessDecided } from "./assistant";
import { changedDay, type Deck, type Place, suggestionsQuery } from "./data";
import { SECTION_NAMES } from "./DeckBoard";

type Suggestion = components["schemas"]["DeckSuggestion"];
type Change = Suggestion["changes"][number];

/** `Add 1 Dark Ruler No More` */
const changeText = ({ card_id: id, name, copies, from_section: from, to_section: to }: Change): string =>
  `${from && to ? "Move" : from ? "Take out" : "Add"} ${copies} ${name ?? `Card ${id}`}`;
/** `From the Main Deck to the Side Deck`: its own line, as a long name may be cut. */
const placeText = ({ from_section: from, to_section: to }: Change): string =>
  from && to ? `From the ${SECTION_NAMES[from]} to the ${SECTION_NAMES[to]}` : from ? `Of the ${SECTION_NAMES[from]}` : `To the ${SECTION_NAMES[to!]}`;

const about = ({ by, at }: Suggestion) => `${by}, ${changedDay(at)}`;

interface Props {
  place: Place;
  revision: string;
  /** Everything of the open deck is saved. */
  settled: boolean;
  /** Undefined where nothing is counted. */
  owned: ((passcode: number) => number) | undefined;
  /** Around a change of the cards by the server; `adopt`, `adoptBack` and `release` end it. */
  session: { hold: () => void; adopt: (deck: Deck, text: string) => void; adoptBack: (deck: Deck, operation: string | null | undefined) => void; release: () => void };
}

/** What an assistant suggested. The words are somebody else's, so they stand here as plain text, and nothing changes before somebody presses Apply. */
export function SuggestionsTab({ place, revision, settled, owned, session }: Props) {
  const client = useQueryClient();
  const { data, error, refetch } = useQuery(suggestionsQuery(place));
  const [connecting, setConnecting] = useState(false);
  const at = (id: string) => ({ path: { filename: place.filename, suggestion_id: id }, query: { folder: place.folder } });
  const dismissing = (id: string, headers = {}) => take(api.POST("/api/v1/decks/{filename}/suggestions/{suggestion_id}/dismiss", { params: at(id), headers }));
  const bringBack = (id: string, headers = {}) => take(api.POST("/api/v1/decks/{filename}/suggestions/{suggestion_id}/undo", { params: at(id), headers }));

  const apply = useChange({
    send: ({ id, deck_changed: changed }: Suggestion, once) => {
      session.hold();
      return unlessDecided(take(api.POST("/api/v1/decks/{filename}/suggestions/{suggestion_id}/apply", { params: at(id), body: { revision, although_changed: changed }, headers: once })));
    },
    refreshes: ["decks"],
    onSaved: (done) => (done ? session.adopt(done.deck, "Suggestion applied") : session.release()),
    onNotSaved: session.release,
  });
  const dismiss = useChange({
    send: ({ id }: Suggestion, once) => unlessDecided(dismissing(id, once)),
    refreshes: ["decks"],
    onSaved: (done, { id }) => done !== null && sayDecided(client, "Suggestion dismissed", (once) => bringBack(id, once), (once) => dismissing(id, once)),
  });
  const reopen = useChange({
    send: ({ id }: Suggestion, once) => {
      session.hold();
      return unlessDecided(take(api.POST("/api/v1/decks/{filename}/suggestions/{suggestion_id}/undo", { params: at(id), headers: once })));
    },
    refreshes: ["decks"],
    onSaved: (done, { state }) => (done && state === "applied" ? session.adoptBack(done.deck, done.undo_id) : session.release()),
    onNotSaved: session.release,
  });

  const all = data?.suggestions ?? [];
  const open = all.filter(({ state }) => state === "open");
  const earlier = all.filter(({ state }) => state !== "open");
  const busy = apply.busy || dismiss.busy || reopen.busy;

  return (
    <section className="decks-suggested" aria-label="Suggestions">
      <div className="decks-suggested-head">
        <h2>Suggestions from your assistant</h2>
        <Button look="quiet" small onClick={() => setConnecting(true)}>How to connect</Button>
      </div>
      <div className="decks-notes">
        <NotSavedNote change={apply} />
        <NotSavedNote change={dismiss} />
        <NotSavedNote change={reopen} />
      </div>
      {error && <Note kind="warn" action={<Button small onClick={() => void refetch()}>Try again</Button>}>{messageOf(error)}</Note>}
      {!data && !error && <LoadingRows label="Loading the suggestions" count={2} />}
      {data && open.length === 0 && <p className="small">Nothing waits for you. Ask your assistant about this deck, and what it suggests stands here.</p>}
      <LargePicture>
        <ul className="decks-suggestions" aria-label="Open suggestions">
          {open.map((one, index) => (
            <li key={one.id}>
              {one.asked && one.asked !== open[index - 1]?.asked && <p className="small">You asked: “{one.asked}”</p>}
              <List label="Changes">
                {one.changes.map((change, number) => {
                  const have = change.to_section && !change.from_section ? owned?.(change.card_id) : undefined;
                  return <Row key={number} before={<Thumb picture={cardPicture(change.card_id)} />} title={changeText(change)} detail={have === undefined ? placeText(change) : `${placeText(change)}, you own ${have === 0 ? "none" : have}`} />;
                })}
              </List>
              <p className="decks-text">{one.reason}</p>
              {one.problem ? <p className="small">Cannot be applied. {one.problem}</p> : one.deck_changed && <p className="small">The deck changed since this was suggested.</p>}
              <div className="decks-suggested-do">
                <small>{about(one)}</small>
                <Button look="quiet" small disabled={busy} onClick={() => dismiss.run(one)}>Dismiss</Button>
                <Button look="main" small disabled={!!one.problem || !settled || busy} onClick={() => apply.run(one)}>{one.deck_changed && !one.problem ? "Apply anyway" : "Apply"}</Button>
              </div>
            </li>
          ))}
        </ul>
      </LargePicture>
      {earlier.length > 0 && (
        <Fold title={`Earlier, ${earlier.length}`}>
          <List label="Earlier suggestions">
            {earlier.map((one) => (
              <Row
                key={one.id}
                title={one.changes.map(changeText).join(", ")}
                detail={[one.state === "applied" ? "Applied" : "Dismissed", about(one), one.state === "applied" && one.problem].filter(Boolean).join(", ")}
                actions={<Button small disabled={busy || (one.state === "applied" && (!!one.problem || !settled))} onClick={() => reopen.run(one)}>{one.state === "applied" ? "Undo" : "Bring back"}</Button>}
              />
            ))}
          </List>
        </Fold>
      )}
      <ConnectDialog open={connecting} onClose={() => setConnecting(false)} />
    </section>
  );
}
