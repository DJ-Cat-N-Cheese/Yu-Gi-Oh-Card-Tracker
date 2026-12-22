import { type CSSProperties, type FocusEvent, type PointerEvent, type ReactNode, useEffect, useEffectEvent, useRef, useState } from "react";
import { createPortal } from "react-dom";

import type { Library } from "../../data/library";
import { CopiesAndPrices, useCardFacts } from "./cardFacts";
import { CardPicture } from "./DeckBoard";

const WAIT_MS = 400; // as the tooltips
const WIDTH = 440;
const LEAST = 300;
const GAP = 12;
const COPIES = 5;

interface Shown {
  passcode: number;
  place: CSSProperties;
  /** There is no room for more than the name. */
  onlyName: boolean;
}

/**
 * Around elements with `data-card`: the mouse resting on one, or the keyboard, shows what the card does, where the
 * copies are and what they cost. Only for the eyes and without anything to press; pressing the card opens the same.
 */
export function CardHint({ library, counting, children }: { library: Library; counting: boolean; children: ReactNode }) {
  const [shown, setShown] = useState<Shown>();
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);
  const byKey = useRef(false);
  const lastKey = useRef("");
  const resting = useRef<EventTarget>(undefined); // what the mouse is on
  const hide = () => {
    clearTimeout(timer.current);
    resting.current = undefined;
    setShown(undefined);
  };
  const wait = (target: EventTarget, key: boolean) => {
    // The sign of a limit or an uncertain price inside has a tooltip of its own.
    const element = target instanceof Element ? target.closest<HTMLElement>("[data-card], [data-tip]") : null;
    const passcode = Number(element?.dataset.card);
    if (!element || !passcode) return;
    byKey.current = key;
    resting.current = key ? undefined : target;
    timer.current = setTimeout(() => {
      // Beside the whole line of a card that was found, so that its buttons stay free.
      if (!element.isConnected || (!key && !element.matches(":hover"))) return;
      const card = (element.closest(".decks-found > li") ?? element).getBoundingClientRect();
      const place = placeBeside(card);
      setShown({ passcode, place: place ?? placeOver(card), onlyName: !place });
    }, WAIT_MS);
  };
  const over = ({ pointerType, buttons, target }: PointerEvent) => {
    if (pointerType !== "mouse") return;
    hide();
    if (buttons === 0) wait(target, false);
  };
  const focus = ({ target }: FocusEvent) => {
    // Closing the window of a card puts the keyboard back on it, which is not asking for the same again.
    if (lastKey.current === "Escape" || !target.matches(":focus-visible")) return;
    hide();
    wait(target, true);
  };
  const scrolled = useEffectEvent(() => {
    // The keyboard scrolls to where it goes, which comes before the hint.
    if (!shown && byKey.current) return;
    const target = resting.current;
    hide();
    if (target) wait(target, false); // the mouse may still be on the same card, and then nothing else says so
  });
  const pressed = useEffectEvent((key: string) => {
    lastKey.current = key;
    hide();
  });
  useEffect(() => {
    const scroll = () => scrolled();
    const key = (event: KeyboardEvent) => pressed(event.key);
    document.addEventListener("scroll", scroll, true);
    document.addEventListener("keydown", key, true);
    return () => {
      document.removeEventListener("scroll", scroll, true);
      document.removeEventListener("keydown", key, true);
      clearTimeout(timer.current);
    };
  }, []);
  return (
    <div className="decks-hinted" onPointerOver={over} onPointerLeave={hide} onPointerDown={hide} onFocus={focus} onBlur={hide}>
      {children}
      {shown && createPortal(<Hint {...shown} library={library} counting={counting} />, document.body)}
    </div>
  );
}

/** On the side with more room, and from the edge of the card to where the window has more height. */
function placeBeside({ left, right, top, bottom }: DOMRect): CSSProperties | undefined {
  const { clientWidth, clientHeight } = document.documentElement;
  const after = clientWidth - right >= left;
  const width = Math.min(WIDTH, (after ? clientWidth - right : left) - 2 * GAP);
  if (width < LEAST) return undefined;
  const down = top + bottom < clientHeight;
  const start = Math.max(GAP, down ? top : clientHeight - bottom);
  return { width, maxHeight: clientHeight - start - GAP, ...(after ? { left: right + GAP } : { left: left - GAP - width }), ...(down ? { top: start } : { bottom: start }) };
}

/** Over the card, or under it at the top of the window. */
function placeOver({ left, right, top, bottom }: DOMRect): CSSProperties {
  const { clientWidth, clientHeight } = document.documentElement;
  const upright = top < 60 ? { top: bottom + GAP } : { bottom: clientHeight - top + GAP };
  return { ...upright, ...(left + right < clientWidth ? { left: Math.max(GAP, left) } : { right: Math.max(GAP, clientWidth - right) }) };
}

function Hint({ passcode, place, onlyName, library, counting }: Shown & { library: Library; counting: boolean }) {
  const { card, line, text } = useCardFacts(library, passcode);
  const name = (card === undefined ? undefined : library.cards.name[card]) ?? `Card ${passcode}`;
  if (onlyName) return <div className="decks-hint decks-hint--name" aria-hidden="true" style={place}>{name}</div>;
  return (
    <div className="decks-hint" aria-hidden="true" style={place}>
      <CardPicture passcode={passcode} name={name} />
      <div className="decks-hint-words">
        <b>{name}</b>
        <p>{card === undefined ? "Not in the catalog" : line}</p>
        {text && <p className="decks-text">{text}</p>}
        <CopiesAndPrices library={library} card={card} counting={counting} most={COPIES} />
      </div>
    </div>
  );
}
