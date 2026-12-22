import { useQuery } from "@tanstack/react-query";
import { type FormEvent, useId, useState } from "react";

import { api, take } from "../../api/client";
import { messageOf } from "../../api/errors";
import { useChange } from "../../data/change";
import type { Library } from "../../data/library";
import { countCards } from "../../data/query/decks";
import { Button, ButtonLink } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { Select } from "../../ui/Field";
import { Loading } from "../../ui/Loading";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { say } from "../../ui/say";
import { Segmented } from "../../ui/Segmented";
import { Stepper } from "../../ui/Stepper";
import { deckQuery, decksQuery, type Schemas } from "./queries";

type Section = "main" | "extra" | "side";
const NAMES: Record<Section, string> = { main: "Main", extra: "Extra", side: "Side" };
const LIMIT = 3;

/** Fusion, Synchro, Xyz and Link monsters, also as Pendulum monsters. */
export const isExtraDeck = (type: string): boolean => /fusion|synchro|xyz|link/i.test(type) && !/token/i.test(type);

/** Puts copies of the card, with the artwork of the page, into one of the decks. */
export function AddToDeckDialog({ open, onClose, library, card, image }: { open: boolean; onClose: () => void; library: Library; card: number; image: number }) {
  return (
    <Dialog open={open} onClose={onClose} title="Add to deck">
      <DeckChoice library={library} card={card} image={image} onClose={onClose} />
    </Dialog>
  );
}

const ROOT = "main"; // decks that are in no folder

function DeckChoice({ library, card, image, onClose }: { library: Library; card: number; image: number; onClose: () => void }) {
  const decks = useQuery(decksQuery);
  const [key, setKey] = useState<string>();
  if (!decks.data) {
    return decks.error
      ? <Note kind="bad" action={<Button small onClick={() => void decks.refetch()}>Try again</Button>}>Your decks could not be loaded. {messageOf(decks.error)}</Note>
      : <Loading lines={3} label="Loading your decks" />;
  }
  const chosen = decks.data.find((deck) => deck.key === key) ?? decks.data[0];
  if (!chosen) {
    return (
      <>
        <p>There is no deck yet.</p>
        <div className="actions"><ButtonLink look="main" to="/decks">Create a deck</ButtonLink></div>
      </>
    );
  }
  return (
    <>
      <Select label="Deck" value={chosen.key} onChange={(event) => setKey(event.target.value)}>
        {decks.data.map((deck) => <option key={deck.key} value={deck.key}>{deck.folder === ROOT ? deck.display_name : `${deck.folder} / ${deck.display_name}`}</option>)}
      </Select>
      <IntoDeck key={chosen.key} library={library} card={card} image={image} deck={chosen} onClose={onClose} />
    </>
  );
}

interface Wanted {
  section: Section;
  quantity: number;
  revision: string;
  content: Schemas["DeckContent"];
}

function IntoDeck({ library, card, image, deck, onClose }: { library: Library; card: number; image: number; deck: Schemas["DeckSummaryModel"]; onClose: () => void }) {
  const form = useId();
  const type = library.cards.type[card]!;
  const first: Section = isExtraDeck(type) ? "extra" : "main";
  const [section, setSection] = useState<Section>(first);
  const [quantity, setQuantity] = useState(1);
  const { data, error, refetch } = useQuery({ ...deckQuery(deck.folder, deck.filename), staleTime: 0, refetchOnMount: "always" });
  const change = useChange<Wanted, Schemas["DeckDetail"]>({
    // The revision goes with it: a deck changed elsewhere meanwhile is not overwritten.
    send: ({ content, revision }, once) => take(api.PUT("/api/v1/decks/{filename}", {
      params: { path: { filename: deck.filename }, query: { folder: deck.folder }, header: { "if-match": `"${revision}"` } }, body: content, headers: once,
    })),
    refreshes: ["decks"],
    onSaved: (_, { quantity: added }) => {
      say(`${added} × ${library.cards.name[card]} added to ${deck.display_name}`);
      onClose();
    },
  });
  if (!data) return error ? <Note kind="bad" action={<Button small onClick={() => void refetch()}>Try again</Button>}>The deck could not be loaded. {messageOf(error)}</Note> : <Loading lines={2} label="Loading the deck" />;
  const content = { main: data.main ?? [], extra: data.extra ?? [], side: data.side ?? [] };
  const there = countCards(library, [...content.main, ...content.extra, ...content.side]).get(library.cards.id[card]!) ?? 0;
  const room = Math.max(0, LIMIT - there);
  const adds = Math.min(quantity, room);
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (adds < 1) return;
    change.run({ section, quantity: adds, revision: data.revision, content: { ...content, [section]: [...content[section], ...Array.from({ length: adds }, () => image)] } });
  };
  return (
    <form id={form} onSubmit={submit}>
      <Segmented label="Where" value={section} onChange={setSection} options={[first, "side" as const].map((one) => ({ value: one, label: `${NAMES[one]} ${content[one].length}` }))} />
      <div className="card-form-number">
        <span><b>Copies</b><small>{there === 0 ? `None in this deck, ${LIMIT} is the limit` : `${there} already in the deck, ${LIMIT} is the limit`}</small></span>
        {room > 0 && <Stepper label="Copies" value={adds} min={1} max={room} onChange={setQuantity} />}
      </div>
      {room === 0 && <Note>No more copies fit. You can still add it to another deck.</Note>}
      <NotSavedNote change={change} />
      <div className="actions">
        <Button onClick={onClose}>Cancel</Button>
        {room > 0 && <Button look="main" type="submit" busy={change.busy}>Add {adds}</Button>}
      </div>
    </form>
  );
}
