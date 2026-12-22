import { useQuery } from "@tanstack/react-query";

import { cardAddress } from "../../data/addresses";
import { manifestQuery, textsQuery } from "../../data/catalog";
import { copyWords, stacksOfCard } from "../../data/copies";
import { entryOf, type Library, traitsOf } from "../../data/library";
import { Button, ButtonLink } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { Icon } from "../../ui/Icon";
import { Stepper } from "../../ui/Stepper";
import type { Look, Section } from "./deck";
import { CardPicture, SECTION_NAMES } from "./DeckBoard";
import { type Limits, limitWord } from "./rules";

export interface OpenCard {
  section: Section;
  passcode: number;
}

interface CardWindowProps {
  card: OpenCard | undefined;
  count: number;
  library: Library;
  look: Look;
  limits: Limits;
  locked: boolean;
  counting: boolean;
  onCount: (count: number) => void;
  onMove: (to: Section) => void;
  onClose: () => void;
}

/** A card of the deck: how many, where, and which copies there are. */
export function CardWindow({ card, onClose, ...rest }: CardWindowProps) {
  const name = card && (rest.look(card.passcode)?.name ?? `Card ${card.passcode}`);
  return (
    <Dialog open={card !== undefined} onClose={onClose} title={name ?? "Card"}>
      {card && <Inside card={card} name={name!} {...rest} />}
    </Dialog>
  );
}

function Inside({ card: { section, passcode }, name, count, library, look, limits, locked, counting, onCount, onMove }: Omit<CardWindowProps, "card" | "onClose"> & { card: OpenCard; name: string }) {
  const facts = look(passcode);
  const card = library.cardOf.get(passcode);
  const version = useQuery(manifestQuery).data?.catalog.version;
  const texts = useQuery({ ...textsQuery(version ?? ""), enabled: version !== undefined && card !== undefined }).data;
  const text = card === undefined ? undefined : texts?.text[card];
  const { cards, stacks } = library;
  const own = card === undefined ? [] : stacksOfCard(library, card).filter((stack) => stacks.quantity[stack]! > 0);
  const owned = own.reduce((sum, stack) => sum + stacks.quantity[stack]!, 0);
  const home: Section = section === "side" ? (facts?.extra ? "extra" : "main") : "side";
  const line = card === undefined ? [] : [
    cards.type[card], cards.attribute[card], cards.race[card], cards.level[card] ? `Level ${cards.level[card]}` : "", cards.link[card] ? `Link ${cards.link[card]}` : "",
    cards.attack[card] === null ? "" : `ATK ${strength(cards.attack[card])}`, cards.defense[card] === null ? "" : `DEF ${strength(cards.defense[card])}`,
  ];
  const word = limitWord(limits.allowed(passcode));
  return (
    <div className="decks-card">
      <CardPicture passcode={passcode} name={name} large />
      <div>
        <p className="small">{line.filter(Boolean).join(", ")}</p>
        {word && <p className="decks-word">{word}</p>}
        <div className="decks-card-count"><span>{SECTION_NAMES[section]}</span><Stepper label={`Copies in the ${SECTION_NAMES[section]}`} value={count} min={0} max={60} disabled={locked} onChange={onCount} /></div>
        <div className="decks-card-do">
          <Button disabled={locked || count === 0} onClick={() => onMove(home)}><Icon name="forward" />To {SECTION_NAMES[home]}</Button>
          {facts && <ButtonLink to={cardAddress(facts.id)}><Icon name="expand" />Card page</ButtonLink>}
        </div>
        {text && <p className="decks-text">{text}</p>}
        {counting && <h3>{owned > 0 ? `You own ${owned}` : "You have no copy of this card"}</h3>}
        <ul className="decks-owned">{own.map((stack) => <li key={JSON.stringify(entryOf(library, stack))}><b>{stacks.quantity[stack]}×</b> {stacks.code[stack]}, {copyWords(traitsOf(library, stack))}</li>)}</ul>
      </div>
    </div>
  );
}

const strength = (value: number | null | undefined) => (value === -1 ? "?" : value);
