import { useState } from "react";

import { fold } from "../../data/text";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { SearchInput } from "../../ui/Field";
import { MenuAt } from "../../ui/Menu";
import { Segmented } from "../../ui/Segmented";
import { type CardAction, cardActions } from "./actions";
import { CardFace } from "./CardFace";
import { type Action, bottomOf, type Card, type Duel, findCard, nameOf, type PileZone, pileOf, PILES, type Side } from "./duel";

export interface OpenPile {
  player: Side;
  zone: PileZone;
  /** Only the cards that were turned up. */
  top?: boolean;
}

interface PileWindowProps {
  duel: Duel;
  open: OpenPile;
  act: (action: Action) => void;
  onZone: (zone: PileZone) => void;
  onAction: (action: CardAction, card: Card) => void;
  onClose: () => void;
}

/** A pile spread out. A card is tapped for its actions. */
export function PileWindow({ duel, open: { player, zone, top = false }, act, onZone, onAction, onClose }: PileWindowProps) {
  const [text, setText] = useState("");
  const [at, setAt] = useState<{ element: HTMLElement; id: string }>();
  const pile = pileOf(duel[player], zone);
  const cards = top ? pile.filter(({ id }) => duel.revealed?.cards.includes(id)) : pile;
  const found = text.trim() ? cards.filter((card) => fold(nameOf(card)).includes(fold(text.trim()))) : cards;
  const chosen = at && findCard(duel, at.id);
  const { name } = PILES.find(({ value }) => value === zone)!;
  const whose = player === bottomOf(duel) ? "" : "Other side: ";
  return (
    <Dialog
      open
      wide
      onClose={onClose}
      title={top ? `${whose}top of the deck` : `${whose}${name}, ${cards.length} ${cards.length === 1 ? "card" : "cards"}`}
      actions={
        <>
          {zone === "MAIN_DECK" && <Button onClick={() => { act({ action: "shuffle", player }); onClose(); }}>Shuffle</Button>}
          <Button look="main" onClick={onClose}>Done</Button>
        </>
      }
    >
      <div className="playtest-window">
        {!top && (
          <>
            <Segmented label="Pile" value={zone} options={PILES} onChange={onZone} />
            {cards.length > 5 && <SearchInput label="Find a card here" value={text} onChange={setText} />}
          </>
        )}
        {found.length === 0 ? <p className="small">{cards.length === 0 ? "No cards here" : "Nothing found"}</p> : (
          <ul className="playtest-tiles">
            {found.map((card) => (
              <li key={card.id}>
                <button type="button" aria-label={card.face_down && card.name !== null ? `${card.name}, face-down` : nameOf(card)} onClick={(event) => setAt({ element: event.currentTarget, id: card.id })}>
                  <CardFace card={card} peek />
                  <span>{nameOf(card)}</span>
                </button>
              </li>
            ))}
          </ul>
        )}
        {found.length > 0 && <p className="small">{text.trim() ? `${found.length} of ${cards.length} match. ` : ""}Tap a card for its actions.</p>}
      </div>
      <MenuAt
        anchor={chosen ? at.element : null}
        label={chosen ? nameOf(chosen) : ""}
        entries={chosen ? cardActions(chosen).map((action) => ({ label: action.label, onSelect: () => onAction(action, chosen) })) : []}
        onClose={() => setAt(undefined)}
      />
    </Dialog>
  );
}
