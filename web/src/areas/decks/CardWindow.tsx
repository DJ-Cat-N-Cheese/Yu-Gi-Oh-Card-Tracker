import { cardAddress } from "../../data/addresses";
import { type Limits, limitWord } from "../../data/banLists";
import type { Library } from "../../data/library";
import { Button, ButtonLink } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { Icon } from "../../ui/Icon";
import { Stepper } from "../../ui/Stepper";
import { CopiesAndPrices, useCardFacts } from "./cardFacts";
import type { Look, Section } from "./deck";
import { CardPicture, SECTION_NAMES } from "./DeckBoard";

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
  const { card, line, text } = useCardFacts(library, passcode);
  const home: Section = section === "side" ? (facts?.extra ? "extra" : "main") : "side";
  const word = limitWord(limits.allowed(passcode));
  return (
    <div className="decks-card">
      <CardPicture passcode={passcode} name={name} large />
      <div>
        <p className="small">{line}</p>
        {word && <p className="decks-word">{word}</p>}
        <div className="decks-card-count"><span>{SECTION_NAMES[section]}</span><Stepper label={`Copies in the ${SECTION_NAMES[section]}`} value={count} min={0} max={60} disabled={locked} onChange={onCount} /></div>
        <div className="decks-card-do">
          <Button disabled={locked || count === 0} onClick={() => onMove(home)}><Icon name="forward" />To {SECTION_NAMES[home]}</Button>
          {facts && <ButtonLink to={cardAddress(facts.id)}><Icon name="expand" />Card page</ButtonLink>}
        </div>
        {text && <p className="decks-text">{text}</p>}
        <CopiesAndPrices library={library} card={card} counting={counting} />
      </div>
    </div>
  );
}
