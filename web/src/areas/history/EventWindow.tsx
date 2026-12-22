import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { api, take } from "../../api/client";
import { messageOf } from "../../api/errors";
import { cardAddress, cardPicture } from "../../data/addresses";
import { useChange } from "../../data/change";
import { Button, ButtonLink } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { LargePicture } from "../../ui/LargePicture";
import { LoadingRows } from "../../ui/Loading";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Note } from "../../ui/Note";
import { List, Row, Thumb } from "../../ui/Row";
import { say } from "../../ui/say";
import { CopyLines } from "./CopyLines";
import { type EventDetail, eventQuery } from "./data";
import { Sum } from "./Sum";
import { CHANGES, deckName, detailOf, type Entry, type HistoryEvent, titleOf } from "./words";

/** What belongs to an entry of the history: its steps, and for each its cards and Undo. */
export function EventWindow({ entry, file, onClose }: { entry: Entry | undefined; file: string | null | undefined; onClose: () => void }) {
  const [shown, setShown] = useState<Entry>(); // stays while the window closes
  const [step, setStep] = useState<HistoryEvent>();
  if (entry && entry !== shown) {
    setShown(entry);
    setStep(undefined);
  }
  const event = step ?? (shown?.length === 1 ? shown[0] : undefined);
  return (
    <>
      <Dialog open={entry !== undefined && event === undefined} onClose={onClose} title={shown ? titleOf(shown) : ""}>
        <p className="small">Done in {shown?.length} steps.</p>
        <List label="Steps">
          {shown?.map((one) => <Row key={one.id} title={titleOf([one])} detail={detailOf([one], file)} onOpen={() => setStep(one)} />)}
        </List>
      </Dialog>
      <Dialog open={entry !== undefined && event !== undefined} onClose={step ? () => setStep(undefined) : onClose} title={event ? titleOf([event]) : ""}>
        {event && <Details key={event.id} event={event} file={file} onClose={onClose} />}
      </Dialog>
    </>
  );
}

function Details({ event, file, onClose }: { event: HistoryEvent; file: string | null | undefined; onClose: () => void }) {
  const { data, error, refetch } = useQuery(eventQuery(event.id));
  const undo = useChange({
    /** The reason why a deck did not come back, or nothing. */
    send: async ({ operation_id, suggestion, decks = [] }: EventDetail["undo"], once): Promise<string | null> => {
      if (operation_id) {
        await take(api.POST("/api/v1/undo", { body: { operation_id }, headers: once }));
        return null;
      }
      if (suggestion) {
        const { folder, filename, id } = suggestion;
        await take(api.POST("/api/v1/decks/{filename}/suggestions/{suggestion_id}/undo", { params: { path: { filename, suggestion_id: id }, query: { folder } }, headers: once }));
        return null;
      }
      const { errors: [first] } = await take(api.POST("/api/v1/decks/restore", { body: { undo: decks }, headers: once }));
      return first ? `${first.filename.replace(/\.ydk$/i, "")}: ${first.error}` : null;
    },
    refreshes: ["collections", "decks", "purchases", "sealed", "imports"],
    onSaved: (reason) => {
      onClose();
      if (reason) say(reason, { bad: true });
      else say(event.kind === "undo" ? "Done again" : "Undone", { brief: true });
    },
  });
  const cards = data?.cards ?? event.cards;
  const left = event.card_count - cards.length;
  const counts = CHANGES.filter((change) => event[change] > 0);
  return (
    <>
      <p className="small">{detailOf([event], file)}{event.entries > 1 && `, ${event.entries} log entries`}</p>
      {counts.length > 1 && <p className="history-sums">{counts.map((change) => <Sum key={change} change={change} copies={event[change]} />)}</p>}
      <NotSavedNote change={undo} />
      {counts.length > 0 && data && <CopyLines lines={data.lines} sums={event} />}
      {counts.length === 0 && cards.length > 0 && (
        <LargePicture>
          <List label="Cards">
            {cards.map(({ card_id, image_id, name }) => (
              <Row
                key={`${card_id} ${image_id}`}
                to={cardAddress(card_id)}
                before={<Thumb picture={cardPicture(image_id ?? card_id)} />}
                title={name}
              />
            ))}
          </List>
        </LargePicture>
      )}
      {cards.length === 0 && event.deck_pictures.length > 0 && (
        <List label="Decks">
          {event.deck_pictures.map(({ deck, pictures }) => <Row key={deck} before={<Thumb picture={cardPicture(pictures[0]!)} />} title={deckName(deck)} detail={deck.includes("/") && !deck.startsWith("main/") ? deck.split("/").slice(0, -1).join(", ") : undefined} />)}
        </List>
      )}
      {data && counts.length === 0 && left > 0 && <p className="small">{left.toLocaleString("en-US")} more cards stand in the full log.</p>}
      {error && !data && <Note kind="warn" action={<Button small onClick={() => void refetch()}>Try again</Button>}>{messageOf(error)}</Note>}
      {!data && !error && (counts.length > 0 || cards.length === 0) && <LoadingRows label="Loading the entry" count={Math.min(6, Math.max(2, event.card_count))} />}
      {data?.undo.reason && <p className="small">{data.undo.reason}</p>}
      <div className="actions">
        <ButtonLink look="quiet" to={`/history/log?${new URLSearchParams(event.id === data?.id && event.entries > 1 ? { correlation_id: event.id } : { q: event.id })}`}>Show in the full log</ButtonLink>
        <Button look="main" busy={undo.busy} disabled={!data?.undo.possible} onClick={() => data && undo.run(data.undo)}>{event.kind === "undo" ? "Redo" : "Undo"}</Button>
      </div>
    </>
  );
}
