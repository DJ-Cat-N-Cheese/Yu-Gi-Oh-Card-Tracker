import { type KeyboardEvent, type MouseEvent, type ReactNode, useRef } from "react";

import { cardPicture } from "../../data/addresses";
import { Button } from "../../ui/Button";
import { BoardArea, BoardCard } from "../../ui/dnd/Board";
import { Icon } from "../../ui/Icon";
import { type Cards, LIMITS, type Look, type Section, SECTIONS, stacks } from "./deck";
import { type Limits, limitWord } from "./rules";

export const SECTION_NAMES = { main: "Main Deck", extra: "Extra Deck", side: "Side Deck" } as const;
const SHORT = { main: "Main", extra: "Extra", side: "Side" } as const;

/** `main:89631139`: the stack of one artwork in an area. */
export const stackId = (section: Section, passcode: number) => `${section}:${passcode}`;
export function readStack(id: string): { section: Section; passcode: number } | undefined {
  const [section, passcode] = id.split(":");
  return SECTIONS.includes(section as Section) ? { section: section as Section, passcode: Number(passcode) } : undefined;
}

export interface Moving {
  /** The stack that was chosen to be moved. */
  picked: string | undefined;
}

interface DeckBoardProps {
  cards: Cards;
  /** Beside the heading of the Main Deck. */
  kinds: ReactNode;
  look: Look;
  limits: Limits;
  missing: Record<Section, number[]> | undefined;
  locked: boolean;
  moving: Moving | undefined;
  onOpen: (id: string) => void;
  /** One copy more or less. */
  onCount: (id: string, by: 1 | -1) => void;
  onPlace: (section: Section) => void;
}

export function DeckBoard({ cards, kinds, look, limits, missing, locked, moving, onOpen, onCount, onPlace }: DeckBoardProps) {
  return (
    <div className="decks-board">
      {SECTIONS.map((section) => {
        const number = cards[section].length;
        const over = number > LIMITS[section];
        return (
          <section key={section} className={`decks-area decks-area--${section}`} aria-label={SECTION_NAMES[section]}>
            <h2>
              {SHORT[section]} <span className={over ? "decks-over" : undefined}>{number}</span>
              {section === "main" && number > 0 && kinds}
              {over && <small className="decks-over">{LIMITS[section]} at most</small>}
              {moving?.picked && <Button small onClick={() => onPlace(section)}>Put it here</Button>}
            </h2>
            <BoardArea area={section} className="decks-stacks" aria-label={SECTION_NAMES[section]}>
              {stacks(cards[section], look).map(({ passcode, count }, at) => (
                <StackTile
                  key={passcode}
                  id={stackId(section, passcode)}
                  section={section}
                  passcode={passcode}
                  name={look(passcode)?.name ?? `Card ${passcode}`}
                  count={count}
                  allowed={limits.allowed(passcode)}
                  points={limits.points?.(passcode)}
                  missing={missing?.[section][at] ?? 0}
                  picked={moving?.picked === stackId(section, passcode)}
                  moving={moving !== undefined}
                  locked={locked}
                  onOpen={onOpen}
                  onCount={onCount}
                />
              ))}
              {number === 0 && <li className="decks-empty">{section === "main" ? "40 to 60 cards. Add some, or drag them here." : "Empty"}</li>}
            </BoardArea>
          </section>
        );
      })}
    </div>
  );
}

interface StackTileProps {
  id: string;
  section: Section;
  passcode: number;
  name: string;
  count: number;
  allowed: number;
  points: number | undefined;
  missing: number;
  picked: boolean;
  moving: boolean;
  locked: boolean;
  onOpen: (id: string) => void;
  onCount: (id: string, by: 1 | -1) => void;
}

function StackTile({ id, section, passcode, name, count, allowed, points, missing, picked, moving, locked, onOpen, onCount }: StackTileProps) {
  const mouse = useRef(false);
  const word = limitWord(allowed);
  const words = [name, `${count} ${count === 1 ? "copy" : "copies"}`, word, points ? `${points} points each` : "", missing > 0 ? `${missing} missing` : ""].filter(Boolean);
  const keys = (event: KeyboardEvent) => {
    if (event.ctrlKey || event.metaKey || event.altKey || locked) return;
    const by = event.key === "+" ? 1 : event.key === "-" || event.key === "Delete" || event.key === "Backspace" ? -1 : undefined;
    if (!by) return;
    event.preventDefault();
    onCount(id, by);
  };
  const takeOut = (event: MouseEvent) => {
    // Holding a finger on a card also asks for this menu, but lifts the card.
    if (!mouse.current || locked) return;
    event.preventDefault();
    onCount(id, -1);
  };
  const picture = <CardPicture passcode={passcode} name={name} />;
  return (
    <BoardCard id={id} area={section} name={name} picture={picture} className={picked ? "decks-stack decks-stack--picked" : "decks-stack"}>
      {(lift) => (
        <>
          <button
            {...(locked || moving ? {} : lift)}
            type="button"
            className="decks-stack-open"
            aria-pressed={moving ? picked : undefined}
            data-tip={name}
            onPointerDownCapture={(event) => { mouse.current = event.pointerType === "mouse"; }}
            onKeyDownCapture={keys}
            onContextMenu={takeOut}
            onClick={() => onOpen(id)}
          >
            <span className="sr">{words.join(", ")}</span>
            <span aria-hidden="true" className={missing > 0 ? "decks-face decks-face--missing" : "decks-face"}>{picture}</span>
            {missing > 0 && <span aria-hidden="true" className="decks-missing">{missing} missing</span>}
            {word && <span aria-hidden="true" className="decks-limit" data-tip={word}>{allowed}</span>}
            {points !== undefined && points > 0 && <span aria-hidden="true" className="decks-limit decks-limit--points">{points}</span>}
            {count > 1 && <span aria-hidden="true" className="decks-count">×{count}</span>}
          </button>
          {!moving && (
            <span className="decks-quick">
              <button type="button" tabIndex={-1} disabled={locked} aria-label={`One ${name} less`} onClick={() => onCount(id, -1)}><Icon name="minus" /></button>
              <button type="button" tabIndex={-1} disabled={locked} aria-label={`One ${name} more`} onClick={() => onCount(id, 1)}><Icon name="plus" /></button>
            </span>
          )}
        </>
      )}
    </BoardCard>
  );
}

/** The picture, and under it the name for as long as there is none. */
export function CardPicture({ passcode, name, large = false }: { passcode: number; name: string; large?: boolean }) {
  return (
    <span className="decks-picture">
      <span aria-hidden="true">{name}</span>
      <img key={passcode} src={cardPicture(passcode, large ? "large" : "normal")} alt="" loading="lazy" decoding="async" draggable={false} onError={(event) => { event.currentTarget.hidden = true; }} />
    </span>
  );
}
