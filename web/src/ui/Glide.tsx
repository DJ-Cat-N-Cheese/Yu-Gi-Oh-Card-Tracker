import { Component, type ReactNode, type RefObject } from "react";

import type { Point } from "./rest";

/** The neighbours are at their new place after this. Also without movement: so long a press may still mean what was there. */
export const GLIDE_MS = 200;
/** Nobody sees sooner where a neighbour has gone and aims there: until then a press means the row that was at this point. */
export const AIM_MS = 400;
/** If more has gone at once, it is another list and nothing glides. */
const MOST_GONE = 12;

type Drawn = Map<unknown, { element: Element; box: DOMRect }>;

interface GlideProps {
  /** The list. Its rows are its children, or stand in parts with a `data-index`. */
  root: RefObject<HTMLElement | null>;
  /** The key of the row in this place. In parts the elements are made anew, so only the key says which is which. */
  keyAt: (place: number) => string | undefined;
  /** Whether the last press was at this point. */
  wasHere: (point: Point) => boolean;
  children: ReactNode;
}
interface Before {
  drawn: Drawn;
  gaps: number;
  list: DOMRect;
}

const GAP = "kept-place";

function look({ root: { current: root }, keyAt }: GlideProps): Before | null {
  if (!root) return null;
  const drawn: Drawn = new Map();
  let gaps = 0;
  const add = (key: unknown, element: Element) => {
    if (element.classList.contains(GAP)) gaps++;
    else if (key !== undefined) drawn.set(key, { element, box: element.getBoundingClientRect() });
  };
  for (const child of root.children) {
    const part = child.getAttribute("data-index");
    if (part === null) add(child, child);
    else {
      const columns = Number(child.getAttribute("data-columns"));
      for (let at = 0; at < Math.min(columns, child.children.length); at++) add(keyAt(Number(part) * columns + at), child.children[at]!);
    }
  }
  return { drawn, gaps, list: root.getBoundingClientRect() };
}

/** Around a list: when an empty place closes, the others glide to their new places instead of jumping. */
export class Glide extends Component<GlideProps> {
  private readonly guard = new Guard();

  override getSnapshotBeforeUpdate(before: GlideProps): Before | null {
    return look(before);
  }

  override componentDidUpdate(_props: GlideProps, _state: unknown, before: Before | null): void {
    const now = before && look(this.props);
    if (!now || now.list.width !== before.list.width) return;
    const gone = [...before.drawn.keys()].filter((key) => !now.drawn.has(key)).length;
    const stayed = [...now.drawn.keys()].filter((key) => before.drawn.has(key));
    if (gone > MOST_GONE || stayed.length === 0 || (gone === 0 && stayed.length === now.drawn.size && now.gaps === before.gaps)) return;
    // A row that comes in takes its place at once: another one gliding away over it would get the press on it.
    const keys = [...now.drawn.keys()];
    if (keys.slice(0, keys.indexOf(stayed.at(-1))).some((key) => !before.drawn.has(key))) return;
    let last = -1;
    const order = new Map([...before.drawn.keys()].map((key, at) => [key, at]));
    if (stayed.some((key) => last > (last = order.get(key)!))) return; // sorted anew
    const moved = stayed.flatMap((key) => {
      const { element, box } = now.drawn.get(key)!;
      const old = before.drawn.get(key)!.box;
      const [x, y] = [old.x - before.list.x - (box.x - now.list.x), old.y - before.list.y - (box.y - now.list.y)];
      return Math.abs(x) + Math.abs(y) > 1 ? [{ element, x, y }] : [];
    });
    if (moved.length === 0) return;
    const glides = matchMedia("(prefers-reduced-motion: reduce)").matches ? [] : moved.map(({ element, x, y }) =>
      element.animate([{ transform: `translate(${x}px, ${y}px)` }, { transform: "none" }], { duration: GLIDE_MS, easing: "ease-out" }));
    this.guard.start({ root: this.props.root.current!, before, now, glides, wasHere: this.props.wasHere, since: performance.now() });
  }

  override componentWillUnmount(): void {
    this.guard.stop();
  }

  override render(): ReactNode {
    return this.props.children;
  }
}

const EVENTS = ["pointerdown", "pointermove", "pointerup", "pointercancel", "mousedown", "touchstart", "contextmenu", "click", "auxclick"] as const;
/** The click of a finger comes a little after it was lifted. */
const CLICK_MS = 600;

interface Gliding {
  root: HTMLElement;
  before: Before;
  now: Before;
  glides: Animation[];
  wasHere: GlideProps["wasHere"];
  since: number;
}
interface Press {
  /** What was meant. Nothing, if the place was empty before the others came. */
  target: Element | undefined;
  isDown: boolean;
}

/** The same event for something else. The point stays the true one, so that dragging begins where the pointer is. */
function again(event: MouseEvent): MouseEvent {
  const { bubbles, cancelable, composed, detail, clientX, clientY, screenX, screenY, button, buttons, ctrlKey, shiftKey, altKey, metaKey } = event;
  const init = { bubbles, cancelable, composed, detail, clientX, clientY, screenX, screenY, button, buttons, ctrlKey, shiftKey, altKey, metaKey };
  if (!(event instanceof PointerEvent)) return new MouseEvent(event.type, init);
  const { pointerId, pointerType, isPrimary } = event;
  return new PointerEvent(event.type, { ...init, pointerId, pointerType, isPrimary });
}

/**
 * For a moment after the rows began to glide, a press means the row that was at this point before, and all of the press
 * goes there. So no fast press gets lost, and none reaches a card that has just come under the pointer.
 */
class Guard {
  private about: Gliding | undefined;
  /** A press that means something else than it hits, until its click has passed, however long it is held. */
  private press: Press | undefined;
  private isPassingOn = false;
  private timer: ReturnType<typeof setTimeout> | undefined;

  start(about: Gliding): void {
    this.about = about;
    for (const name of EVENTS) window.addEventListener(name, this.hear, { capture: true, passive: false });
    if (!this.press) this.stopAfter(AIM_MS);
  }

  stop(): void {
    clearTimeout(this.timer);
    [this.about, this.press] = [undefined, undefined];
    for (const name of EVENTS) window.removeEventListener(name, this.hear, true);
  }

  private stopAfter(ms: number): void {
    clearTimeout(this.timer);
    this.timer = setTimeout(() => {
      this.press = undefined;
      const left = this.about ? AIM_MS - (performance.now() - this.about.since) : 0; // others may glide since
      if (left > 0) this.stopAfter(left);
      else this.stop();
    }, ms);
  }

  /** Undefined if the press means what it hits. */
  private meant({ target, clientX, clientY }: PointerEvent): Press | undefined {
    const { root, before, now, glides, wasHere, since } = this.about!;
    if (!(target instanceof Element && root.contains(target)) || target.closest(`.${GAP}`)) return undefined;
    if (performance.now() - since >= (wasHere({ clientX, clientY }) ? GLIDE_MS : AIM_MS)) return undefined;
    const list = root.getBoundingClientRect(); // the page may have been scrolled since
    const [x, y] = [clientX - list.x + before.list.x, clientY - list.y + before.list.y];
    const [key, old] = [...before.drawn].find(([, { box }]) => x >= box.left && x <= box.right && y >= box.top && y <= box.bottom) ?? [];
    const row = now.drawn.get(key)?.element;
    if (!old || !row?.isConnected) return { target: undefined, isDown: true };
    if (row.contains(target)) return undefined;
    for (const glide of glides) glide.finish(); // nothing lies over it any more
    const { x: left, y: top } = row.getBoundingClientRect();
    const part = document.elementFromPoint(left + x - old.box.x, top + y - old.box.y);
    return { target: part && row.contains(part) ? part : row, isDown: true };
  }

  private readonly hear = (event: Event): void => {
    if (!this.about || this.isPassingOn) return;
    const { type } = event;
    if (type === "pointerdown") {
      this.press = this.meant(event as PointerEvent);
      if (this.press) clearTimeout(this.timer);
      else this.stopAfter(Math.max(0, AIM_MS - (performance.now() - this.about.since)));
    }
    const { press } = this;
    if (!press || (type === "pointermove" && !press.isDown)) return;
    if (type === "click" && (event as MouseEvent).detail === 0) return; // by keyboard
    event.stopImmediatePropagation();
    // A swipe may begin here: it still scrolls the page. And without its `pointerdown` a mouse would have no `mousedown`.
    if (type !== "touchstart" && !(type === "pointerdown" && press.target) && event.cancelable) event.preventDefault();
    if (type === "pointerup" || type === "pointercancel") {
      press.isDown = false;
      this.stopAfter(CLICK_MS);
    }
    if (!press.target || type === "touchstart") return;
    this.isPassingOn = true;
    try {
      press.target.dispatchEvent(again(event as MouseEvent));
      if (type === "mousedown") press.target.closest("input")?.focus({ preventScroll: true });
    } finally {
      this.isPassingOn = false;
    }
  };
}
