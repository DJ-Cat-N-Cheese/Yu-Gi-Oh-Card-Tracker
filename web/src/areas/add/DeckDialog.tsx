import { queryOptions, useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";

import { api, take } from "../../api/client";
import { messageOf } from "../../api/errors";
import type { Library } from "../../data/library";
import { Button } from "../../ui/Button";
import { Combobox } from "../../ui/Combobox";
import { Dialog } from "../../ui/Dialog";
import { counted } from "../../ui/Figures";
import { Loading } from "../../ui/Loading";
import { Note } from "../../ui/Note";
import { List, Row } from "../../ui/Row";
import { Stepper } from "../../ui/Stepper";
import { deckInCatalog, type NewCopies, newCopyWords } from "./copies";

const HOUR = 60 * 60 * 1000;
const decksQuery = queryOptions({
  queryKey: ["app", "printed decks"],
  queryFn: async ({ signal }) => (await take(api.GET("/api/v1/add/decks", { signal }))).decks,
  staleTime: HOUR,
  retry: false,
});
const cardsQuery = (title: string) =>
  queryOptions({
    queryKey: ["app", "printed decks", title],
    queryFn: async ({ signal }) => (await take(api.GET("/api/v1/add/decks/cards", { params: { query: { title } }, signal }))).cards,
    staleTime: HOUR,
    retry: false,
  });

const KINDS = { structure: "Structure Deck", starter: "Starter Deck", other: "Ready-made deck" } as const;

interface Props {
  library: Library;
  copies: NewCopies;
  /** Every printing of the deck with its rarity there and the number of copies. */
  onAdd: (title: string, cards: { printing: number; rarity: string; quantity: number }[]) => void;
  onClose: () => void;
}

/** All cards of a structure or starter deck in one step. */
export function DeckDialog({ open, ...rest }: Props & { open: boolean }) {
  return <Dialog open={open} onClose={rest.onClose} title="Add a structure deck"><DeckChoice {...rest} /></Dialog>;
}

function DeckChoice(props: Props) {
  const decks = useQuery(decksQuery);
  const [title, setTitle] = useState<string | null>(null);
  if (!decks.data) return decks.error ? <Failed error={decks.error} onAgain={() => void decks.refetch()} /> : <Loading lines={3} label="Loading the list of decks" />;
  return (
    <div className="add-form">
      <Combobox label="Deck" placeholder="Name of the deck" value={title} onChange={setTitle} options={decks.data.map((deck) => ({ value: deck.title, label: deck.title, detail: KINDS[deck.kind] }))} />
      {title === null
        ? <div className="actions"><Button onClick={props.onClose}>Cancel</Button></div>
        : <DeckCards key={title} title={title} {...props} />}
    </div>
  );
}

const Failed = ({ error, onAgain }: { error: Error; onAgain: () => void }) => <Note kind="bad" action={<Button small onClick={onAgain}>Try again</Button>}>{messageOf(error)}</Note>;

function DeckCards({ title, library, copies, onAdd, onClose }: Props & { title: string }) {
  const { data, error, refetch } = useQuery(cardsQuery(title));
  const [decks, setDecks] = useState(1);
  const deck = useMemo(() => data && deckInCatalog(library, data), [library, data]);
  if (!deck) return error ? <Failed error={error} onAgain={() => void refetch()} /> : <Loading lines={6} label="Loading its cards" />;
  const { found, missing } = deck;
  const inOne = found.reduce((sum, { line }) => sum + line.quantity, 0);
  const add = () => {
    onAdd(title, found.map(({ line, printing }) => ({ printing, rarity: line.rarity, quantity: line.quantity * decks })));
    onClose();
  };
  return (
    <>
      <p className="small">Promo and bonus cards are not in the list. Add them by hand.</p>
      {missing.length > 0 && (
        <Note kind="warn">Not in your card data, so not added: {missing.map(({ name, set_code }) => `${name || "a card"} (${set_code})`).join(", ")}</Note>
      )}
      <div className="add-deck">
        <List label="Its cards">
          {found.map(({ line }, index) => <Row key={index} title={line.name || library.cards.name[library.printings.card[found[index]!.printing]!]} detail={`${line.set_code}, ${line.rarity}`} figure={`${line.quantity}×`} />)}
        </List>
      </div>
      <p className="small">New copies: {newCopyWords(library, copies)}</p>
      <div className="add-number"><span aria-hidden="true">How many decks</span><Stepper label="How many decks" value={decks} min={1} max={99} onChange={setDecks} /></div>
      <div className="actions">
        <Button onClick={onClose}>Cancel</Button>
        <Button look="main" disabled={found.length === 0} onClick={add}>Add {counted(inOne * decks, "copy")}</Button>
      </div>
    </>
  );
}
