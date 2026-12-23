import { type KeyboardEvent, type MouseEvent, type PointerEvent, type ReactNode, useRef } from "react";

import { cardPicture } from "../../data/addresses";
import { type Limits, limitWord } from "../../data/banLists";
import { Button, IconButton } from "../../ui/Button";
import { BoardArea, BoardCard } from "../../ui/dnd/Board";
import { useFailedPictures } from "../../ui/failedPicture";
import { Icon } from "../../ui/Icon";
import { Segmented } from "../../ui/Segmented";
import { useSharpPicture } from "../../ui/sharpPicture";
import { SwipeRow } from "../../ui/SwipeRow";
import { hinted } from "./cardFacts";
import { type Cards, LIMITS, type Look, type Section, SECTIONS, stacks } from "./deck";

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

export const VIEWS = ["tiles", "large", "list"] as const;
export type View = (typeof VIEWS)[number];

interface DeckBoardProps {
  cards: Cards;
  /** Beside the heading of the Main Deck. */
  kinds: ReactNode;
  look: Look;
  limits: Limits;
  missing: Record<Section, number[]> | undefined;
  locked: boolean;
  moving: Moving | undefined;
  view: View;
  onView: (view: View) => void;
  onOpen: (id: string) => void;
  /** One copy more or less. */
  onCount: (id: string, by: 1 | -1) => void;
  /** All copies of the stack leave the deck. */
  onRemove: (id: string) => void;
  onPlace: (section: Section) => void;
}

export function DeckBoard({ cards, kinds, look, limits, missing, locked, moving, view, onView, onOpen, onCount, onRemove, onPlace }: DeckBoardProps) {
  return (
    <div className="decks-board">
      {SECTIONS.map((section) => {
        const number = cards[section].length;
        const Stack = view === "list" ? StackRow : StackTile;
        const over = number > LIMITS[section];
        return (
          <section key={section} className={`decks-area decks-area--${section}`} aria-label={SECTION_NAMES[section]}>
            <div className="decks-area-head"><h2>
              {SHORT[section]} <span className={over ? "decks-over" : undefined}>{number}</span>
              {section === "main" && number > 0 && kinds}
              {over && <small className="decks-over">{LIMITS[section]} at most</small>}
              {moving?.picked && <Button small onClick={() => onPlace(section)}>Put it here</Button>}
            </h2>
              {section === "main" && (
                <Segmented
                  label="Show the deck as"
                  value={view}
                  onChange={onView}
                  options={[{ value: "tiles", label: <><Icon name="tiles" /><span className="sr">Pictures</span></> }, { value: "large", label: <><Icon name="expand" /><span className="sr">Large pictures</span></> }, { value: "list", label: <><Icon name="list" /><span className="sr">List</span></> }]}
                />
              )}
            </div>
            <BoardArea area={section} className={view === "list" ? "decks-lines" : view === "large" ? "decks-stacks decks-stacks--large" : "decks-stacks"} aria-label={SECTION_NAMES[section]}>
              {stacks(cards[section], look).map(({ passcode, count }, at) => (
                <Stack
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
                  onRemove={onRemove}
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
  onRemove: (id: string) => void;
}

/** What the picture and the line of a stack have in common: its words, keys and the right mouse button. */
function useStack({ id, passcode, name, count, allowed, points, missing, locked, moving, picked, onOpen, onCount }: StackTileProps, tip?: string) {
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
  return {
    word,
    words: words.join(", "),
    button: {
      ...hinted(passcode, tip), type: "button", "aria-pressed": moving ? picked : undefined, "data-opens": moving ? undefined : "",
      onPointerDownCapture: (event: PointerEvent) => { mouse.current = event.pointerType === "mouse"; },
      onKeyDownCapture: keys, onContextMenu: takeOut, onClick: () => onOpen(id),
    } as const,
  };
}

/** One line for each stack. A finger can swipe it out of the deck. */
function StackRow(props: StackTileProps) {
  const { id, section, passcode, name, count, points, missing, picked, moving, locked, onCount, onRemove } = props;
  const { word, words, button } = useStack(props);
  const picture = <CardPicture passcode={passcode} name={name} />;
  return (
    <BoardCard id={id} area={section} name={name} picture={picture} className={picked ? "decks-lined decks-lined--picked" : "decks-lined"}>
      {(lift) => (
        <SwipeRow action="Remove from deck" disabled={locked || moving} onSwipe={() => onRemove(id)}>
          <div className="decks-line-in">
            <button {...(locked || moving ? {} : lift)} {...button} className="decks-line-open">
              <span className="sr">{words}</span>
              <span aria-hidden="true" className="decks-line-picture">{picture}</span>
              <span aria-hidden="true" className="decks-line-text">
                <b>{name}</b>
                <small>
                  {missing > 0 && <Owned count={count} missing={missing} />}
                  {word && <span className="decks-word">{word}</span>}
                  {!!points && <span>{points} points each</span>}
                </small>
              </span>
            </button>
            {moving ? <b aria-hidden="true">{count}</b> : (
              <span className="decks-line-count">
                <IconButton icon="minus" label={`One ${name} less`} disabled={locked} onClick={() => onCount(id, -1)} />
                <b aria-hidden="true">{count}</b>
                <IconButton icon="plus" label={`One ${name} more`} disabled={locked} onClick={() => onCount(id, 1)} />
              </span>
            )}
          </div>
        </SwipeRow>
      )}
    </BoardCard>
  );
}

function StackTile(props: StackTileProps) {
  const { id, section, passcode, name, count, allowed, points, missing, picked, moving, locked, onCount } = props;
  const { word, words, button } = useStack(props, props.name);
  const picture = <CardPicture passcode={passcode} name={name} />;
  return (
    <BoardCard id={id} area={section} name={name} picture={picture} className={picked ? "decks-stack decks-stack--picked" : "decks-stack"}>
      {(lift) => (
        <>
          <button
            {...(locked || moving ? {} : lift)}
            {...button}
            className="decks-stack-open"
          >
            <span className="sr">{words}</span>
            <span aria-hidden="true" className={missing > 0 ? "decks-face decks-face--missing" : "decks-face"}>{picture}</span>
            {word && <span aria-hidden="true" className="decks-limit" data-tip={word}>{allowed}</span>}
            {points !== undefined && points > 0 && <span aria-hidden="true" className="decks-limit decks-limit--points">{points}</span>}
            {missing > 0 ? <Owned count={count} missing={missing} /> : count > 1 && <span aria-hidden="true" className="decks-count">×{count}</span>}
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

/** `1/3`: one of three is there. The name of the button says it in words. */
const Owned = ({ count, missing }: { count: number; missing: number }) => <span aria-hidden="true" className="decks-count decks-count--missing">{count - missing}/{count}</span>;

/** The picture, and under it the name for as long as there is none. */
export function CardPicture({ passcode, name, large = false }: { passcode: number; name: string; large?: boolean }) {
  const image = useRef<HTMLImageElement>(null);
  const [failed, fail] = useFailedPictures();
  const base = cardPicture(passcode, large ? "large" : "normal");
  const shown = !failed.has(base);
  const address = useSharpPicture(shown && !large ? base : undefined, image);
  return (
    <span className="decks-picture">
      <span aria-hidden="true">{name}</span>
      {shown && <img key={passcode} ref={image} src={large ? base : address} alt="" loading="lazy" decoding="async" draggable={false} onError={() => fail(base)} />}
    </span>
  );
}
