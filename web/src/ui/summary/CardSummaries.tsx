import "./CardSummaries.css";

import { useQueryClient } from "@tanstack/react-query";
import { type CSSProperties, type FocusEvent, type MouseEvent as ReactMouseEvent, type PointerEvent, type ReactNode, type SyntheticEvent, useEffect, useEffectEvent, useRef, useState } from "react";
import { createPortal } from "react-dom";

import { largePicture } from "../../data/addresses";
import { textsQuery } from "../../data/catalog";
import type { Library } from "../../data/library";
import { loadLater } from "../loadLater";
import { placeAt } from "./place";

const WAIT_MS = 400; // as the tooltips
/** From one card to the next while a summary is open, so a way across a corner of the next card changes nothing. */
const NEXT_MS = 100;
/** To get from the card to its summary. */
const LEAVE_MS = 250;
const PRESS_PX = 6; // a hand is never quite still

/** The card itself: it opens the card, or ticks it. Never what adds, takes out or moves copies. */
const OPENS = "a.tile-open, label.tile-open, a[data-card], [data-opens]";

/** What a page of the collection says about a card. */
const inCollection = loadLater(() => import("./CollectionWords"));

interface CardSummariesProps {
  library: Library;
  /** The words beside the picture for the `data-card` of an element. Without it: what the owner has of it. */
  renderWords?: (card: string) => ReactNode;
  /** Off where the page hides prices. */
  prices?: boolean;
  /** The copies that count for a printing, where those are not only its own. */
  copiesOf?: ((printing: number) => readonly number[]) | undefined;
  children: ReactNode;
}

interface Shown {
  card: string;
  picture: string | undefined;
  place: CSSProperties;
}

/**
 * Around elements with `data-card`: the mouse resting on one, or the keyboard, shows what the card is and does. The
 * mouse can go into the summary, to scroll or to mark its text. Only for the eyes and without anything to press;
 * pressing the card opens the same, also where the summary lies over it in a small window. A finger never sees it.
 */
export function CardSummaries({ library, renderWords, prices = true, copiesOf, children }: CardSummariesProps) {
  const [shown, setShown] = useState<Shown>();
  const client = useQueryClient();
  const opening = useRef<ReturnType<typeof setTimeout>>(undefined);
  const closing = useRef<ReturnType<typeof setTimeout>>(undefined);
  const near = useRef<{ element: HTMLElement; x: number | undefined }>(undefined); // the card under the mouse, or with the keyboard
  const open = useRef<HTMLElement>(undefined); // the card whose summary is open
  const done = useRef<HTMLElement>(undefined); // it was pressed or closed: nothing more until the mouse has left it
  const inside = useRef(false); // the mouse is in the summary
  const marks = useRef(false); // and marks text there
  const began = useRef<{ x: number; y: number; hadMarks: boolean }>(undefined); // where it was pressed there
  const lastKey = useRef("");
  const { module: collection } = inCollection.useLater(shown !== undefined && !renderWords);

  const stop = () => {
    clearTimeout(opening.current);
    clearTimeout(closing.current);
  };
  const hide = () => {
    stop();
    open.current = undefined;
    inside.current = false;
    marks.current = false;
    setShown(undefined);
  };
  const show = () => {
    const { element, x } = near.current ?? {};
    if (!element?.isConnected || (x !== undefined && !element.matches(":hover"))) return;
    const box = element.closest("li") ?? element; // the whole line, so that its buttons stay free
    const picture = box.querySelector<HTMLImageElement>(PICTURES);
    open.current = element;
    setShown({ card: element.dataset.card!, picture: picture && !picture.hidden ? picture.currentSrc || picture.src : undefined, place: placeAt(box.getBoundingClientRect(), x) });
  };
  const wait = (element: HTMLElement, x: number | undefined, ms: number) => {
    near.current = { element, x };
    stop();
    void client.prefetchQuery(textsQuery(library.version));
    if (!renderWords) void inCollection.start();
    opening.current = setTimeout(show, ms);
  };
  const leave = () => {
    if (marks.current) return;
    stop();
    near.current = undefined;
    done.current = undefined;
    inside.current = false;
    closing.current = setTimeout(hide, LEAVE_MS);
  };
  const over = ({ pointerType, buttons, target, clientX }: PointerEvent) => {
    if (pointerType !== "mouse" || marks.current || !window.matchMedia("(hover: hover)").matches) return;
    if (buttons > 0) return hide();
    const element = target instanceof Element ? target.closest<HTMLElement>("[data-card]") : null;
    if (!element) return leave();
    inside.current = false;
    if (element !== done.current) done.current = undefined;
    if (element === done.current) return;
    if (element === open.current) {
      stop();
      near.current = { element, x: clientX };
    } else if (element !== near.current?.element) wait(element, clientX, open.current ? NEXT_MS : WAIT_MS);
    else near.current.x = clientX;
  };
  const pressed = () => {
    done.current = near.current?.element;
    hide();
  };
  /**
   * A plain press where the summary lies over its own card is meant for the card, never for a small button that nobody
   * sees there. Marking text, or ending that, is not.
   */
  const through = (event: ReactMouseEvent<HTMLElement>) => {
    event.stopPropagation();
    const { clientX: x, clientY: y, currentTarget: summary } = event;
    const from = began.current;
    const card = open.current?.closest("li") ?? open.current;
    if (!card || !from || from.hadMarks || !getSelection()!.isCollapsed || Math.hypot(x - from.x, y - from.y) > PRESS_PX) return;
    const below = document.elementsFromPoint(x, y).find((one) => !summary.contains(one));
    const opens = card.matches(OPENS) ? card : card.querySelector(OPENS);
    if (!below || !card.contains(below) || !opens) return;
    done.current = open.current;
    near.current = undefined;
    hide();
    const { ctrlKey, metaKey, shiftKey, altKey } = event;
    opens.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true, view: window, detail: 1, clientX: x, clientY: y, ctrlKey, metaKey, shiftKey, altKey }));
  };
  const focus = ({ target }: FocusEvent) => {
    // Closing the window of a card puts the keyboard back on it, which is not asking for the same again.
    if (lastKey.current === "Escape" || !target.matches(":focus-visible")) return;
    const element = target.closest<HTMLElement>("[data-card]");
    if (element) wait(element, undefined, WAIT_MS);
  };
  const enter = () => {
    stop();
    near.current = undefined;
    inside.current = true;
  };

  const scrolled = useEffectEvent((event: Event) => {
    if (event.target instanceof Element && event.target.closest(".card-summary")) return;
    if (marks.current) return; // marking to the edge of the window scrolls the page
    const { element, x } = near.current ?? {};
    // The keyboard scrolls to where it goes, which comes before the summary.
    if (element && x === undefined && !open.current) return;
    hide();
    if (element && element !== done.current) wait(element, x, WAIT_MS); // it may still be the same card, and then nothing else says so
  });
  const key = useEffectEvent((event: KeyboardEvent) => {
    lastKey.current = event.key;
    if (inside.current && event.key !== "Escape") return; // the marked text is copied
    if (event.key === "Escape") done.current = near.current?.element ?? open.current;
    hide();
  });
  const released = useEffectEvent(({ target }: Event) => {
    if (!marks.current) return;
    marks.current = false;
    if (!(target instanceof Element && target.closest(".card-summary"))) leave(); // let go outside, where the mouse may now rest
  });
  useEffect(() => {
    const onScroll = (event: Event) => scrolled(event);
    const onKey = (event: KeyboardEvent) => key(event);
    const onUp = (event: Event) => released(event);
    document.addEventListener("scroll", onScroll, true);
    document.addEventListener("keydown", onKey, true);
    document.addEventListener("pointerup", onUp, true);
    document.addEventListener("pointercancel", onUp, true);
    return () => {
      document.removeEventListener("scroll", onScroll, true);
      document.removeEventListener("keydown", onKey, true);
      document.removeEventListener("pointerup", onUp, true);
      document.removeEventListener("pointercancel", onUp, true);
      clearTimeout(opening.current);
      clearTimeout(closing.current);
    };
  }, []);

  const content = shown && (renderWords ? renderWords(shown.card) : collection && <collection.CollectionWords library={library} name={shown.card} prices={prices} copiesOf={copiesOf} />);
  return (
    <div className="summaries" onPointerOver={over} onPointerLeave={leave} onPointerDown={pressed} onFocus={focus} onBlur={() => inside.current || hide()}>
      {children}
      {shown && content && createPortal(
        <div
          key={shown.card}
          className="card-summary"
          aria-hidden="true"
          style={shown.place}
          onPointerOver={(event) => { event.stopPropagation(); if (!marks.current) enter(); }}
          onPointerDown={(event) => {
            event.stopPropagation();
            marks.current = true;
            began.current = { x: event.clientX, y: event.clientY, hadMarks: !getSelection()!.isCollapsed };
          }}
          onMouseDown={still}
          onClick={through}
          onFocus={still}
          onBlur={still}
        >
          {shown.picture && (
            <span className="card-summary-picture" style={{ backgroundImage: `url("${shown.picture}")` }}>
              <img alt="" draggable={false} src={largePicture(pathOf(shown.picture))} onError={(event) => { event.currentTarget.hidden = true; }} />
            </span>
          )}
          <div className="card-summary-words" tabIndex={-1}>{content}</div>
        </div>,
        document.body,
      )}
    </div>
  );
}

const PICTURES = ".art img, img.thumb, .decks-picture img, .decks-grab img";
const pathOf = (address: string) => {
  const { pathname, search } = new URL(address);
  return pathname + search;
};
/** The page around it is not meant by what happens in the summary. */
const still = (event: SyntheticEvent) => event.stopPropagation();
