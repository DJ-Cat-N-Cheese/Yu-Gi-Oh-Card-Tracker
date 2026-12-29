import { Component, type ReactNode, type RefObject } from "react";

import { isNear, type Point, REST_MS } from "./rest";

/** The neighbours are at their new place after this. Also without movement: so long a press may still mean what was there. */
export const GLIDE_MS = 200;
/** Nobody sees sooner where a neighbour has gone and aims there: until then a press means the row that was at this point. */
export const AIM_MS = 400;
/** A glide that is not over after this is not waited for: presses would go to the row that once was there for ever. */
const LATE_MS = 3000;
/** If more has gone at once, it is another list and nothing glides. */
const MOST_GONE = 12;

/** So long after the person pressed or typed, a row that comes in is what they asked for, e.g. a line that opens. */
const OWN_MS = 500;
let actedAt = -Infinity;
const acted = (event: Event): void => {
  if (event.isTrusted) actedAt = performance.now();
};
if (typeof window !== "undefined") for (const name of ["click", "keydown"]) window.addEventListener(name, acted, true);

type Drawn = Map<unknown, { element: Element; box: DOMRect }>;

interface GlideProps {
  /** The list. Its rows are its children, or stand in parts with a `data-index`. */
  root: RefObject<HTMLElement | null>;
  /** The key of the row in this place. In parts the elements are made anew, so only the key says which is which. */
  keyAt: (place: number) => string | undefined;
  /** Where the last press was. */
  lastPress: () => Point | undefined;
  /** The page scrolls so that the rows stay where they are on the screen; then nothing is to be done. */
  isStill?: () => boolean;
  children: ReactNode;
}
interface Before {
  drawn: Drawn;
  gaps: number;
  list: DOMRect;
  /** A part that a row has opened below itself, marked `data-opened`: the person asked for it. */
  opened: Element | null;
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
  return { drawn, gaps, list: root.getBoundingClientRect(), opened: root.querySelector(":scope > [data-opened]") };
}

/** Around a list: when an empty place closes, the others glide to their new places instead of jumping. */
export class Glide extends Component<GlideProps> {
  private readonly guard = new Guard();

  override getSnapshotBeforeUpdate(before: GlideProps): Before | null {
    return look(before);
  }

  override componentDidUpdate(_props: GlideProps, _state: unknown, before: Before | null): void {
    const now = before && !this.props.isStill?.() && look(this.props);
    // Opening or closing a part of a row moves the others at once, as the person expects.
    if (!now || now.list.width !== before.list.width || now.opened !== before.opened) return;
    const gone = [...before.drawn.keys()].filter((key) => !now.drawn.has(key)).length;
    const stayed = [...now.drawn.keys()].filter((key) => before.drawn.has(key));
    if (gone > MOST_GONE || stayed.length === 0 || (gone === 0 && stayed.length === now.drawn.size && now.gaps === before.gaps)) return;
    const keys = [...now.drawn.keys()];
    const cameIn = keys.slice(0, keys.indexOf(stayed.at(-1))).some((key) => !before.drawn.has(key));
    let last = -1;
    const order = new Map([...before.drawn.keys()].map((key, at) => [key, at]));
    if (stayed.some((key) => last > (last = order.get(key)!))) return; // sorted anew
    // Then what an earlier change left to guard is out of date too.
    if (cameIn && performance.now() - actedAt < OWN_MS) return this.guard.stop();
    const moved = stayed.flatMap((key) => {
      const { element, box } = now.drawn.get(key)!;
      const old = before.drawn.get(key)!.box;
      const [x, y] = [old.x - before.list.x - (box.x - now.list.x), old.y - before.list.y - (box.y - now.list.y)];
      return Math.abs(x) + Math.abs(y) > 1 ? [{ element, x, y }] : [];
    });
    if (moved.length === 0) return;
    // A row that comes in takes its place at once: another one gliding away over it would get the press on it. The guard
    // still holds, so a press just after means the row that was seen there.
    const glides = cameIn || matchMedia("(prefers-reduced-motion: reduce)").matches ? [] : moved.map(({ element, x, y }) =>
      element.animate([{ transform: `translate(${x}px, ${y}px)` }, { transform: "none" }], { duration: GLIDE_MS, easing: "ease-out" }));
    this.guard.start({ root: this.props.root.current!, before, now, glides, lastPress: this.props.lastPress(), since: performance.now() });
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
  /** The one before they began. */
  lastPress: Point | undefined;
  since: number;
}
/** A row and a point in it. */
interface Spot {
  key: unknown;
  x: number;
  y: number;
}
interface Press {
  /** What was meant. Nothing, if the place was empty before the others came, or the row has gone. */
  target: Element | undefined;
  spot?: Spot;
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
  /** No frame yet with the rows at their new places: what was there before is still on the screen. */
  private unseen = false;
  /** A press that means something else than it hits, until its click has passed, however long it is held. */
  private press: Press | undefined;
  private isPassingOn = false;
  /** Fast presses at one place mean one row, also when the first of them was passed on. */
  private series: { spot: Spot; place: Point; at: number } | undefined;
  private timer: ReturnType<typeof setTimeout> | undefined;

  start(about: Gliding): void {
    this.about = about;
    this.unseen = true;
    requestAnimationFrame(() => {
      if (this.about !== about) return;
      about.since = performance.now();
      this.unseen = false;
    });
    for (const name of EVENTS) window.addEventListener(name, this.hear, { capture: true, passive: false });
    if (!this.press) this.stopAfter(AIM_MS);
  }

  stop(): void {
    clearTimeout(this.timer);
    [this.about, this.press, this.series] = [undefined, undefined, undefined];
    for (const name of EVENTS) window.removeEventListener(name, this.hear, true);
  }

  /**
   * Since the rows began to glide, as it was seen: a busy computer shows it late, and until then somebody aims at what was
   * there. Counted from the first frame after the change, or from when the browser says it began to draw them, if that is
   * later. When the page hears that they have arrived says nothing: they glide on also while the page is busy.
   */
  private get passed(): number {
    if (!this.about) return Infinity;
    const now = performance.now();
    const { glides, since } = this.about;
    if (now - since < LATE_MS && (this.unseen || glides.some(({ playState }) => playState === "running"))) return 0;
    return now - Math.max(since, ...glides.map(({ startTime }) => Number(startTime ?? 0)));
  }

  private stopAfter(ms: number): void {
    clearTimeout(this.timer);
    this.timer = setTimeout(() => {
      this.press = undefined;
      const left = AIM_MS - this.passed; // others may glide since
      if (left > 0) this.stopAfter(left);
      else this.stop();
    }, ms);
  }

  private part({ key, x, y }: Spot): Element | undefined {
    const row = this.about?.now.drawn.get(key)?.element;
    if (!row?.isConnected) return undefined;
    for (const glide of this.about!.glides) glide.finish(); // nothing lies over it any more
    const box = row.getBoundingClientRect();
    const [left, top] = [box.x + x, box.y + y];
    const part = document.elementFromPoint(left, top);
    if (part && row.contains(part)) return part;
    // It may have gone out of view or under the bar at the bottom: then by where its buttons are.
    return [...row.querySelectorAll("button, a, input")].find((one) => {
      const at = one.getBoundingClientRect();
      return left >= at.left && left <= at.right && top >= at.top && top <= at.bottom;
    }) ?? row;
  }

  /** Undefined if the press means what it hits. */
  private meant({ target, clientX, clientY }: PointerEvent): Press | undefined {
    const { root, before, now, lastPress } = this.about!;
    const place = { clientX, clientY };
    const at = performance.now();
    const series = this.series && at - this.series.at <= REST_MS && isNear(this.series.place, place) ? this.series : undefined;
    this.series = undefined;
    if (!(target instanceof Element && root.contains(target)) || target.closest(`.${GAP}`)) return undefined;
    let spot = series?.spot;
    if (!spot) {
      const passed = this.passed;
      if (passed >= (isNear(lastPress, place) ? GLIDE_MS : AIM_MS)) return undefined;
      const list = root.getBoundingClientRect(); // the page may have been scrolled since
      const [x, y] = [clientX - list.x + before.list.x, clientY - list.y + before.list.y];
      const [key, old] = [...before.drawn].find(([, { box }]) => x >= box.left && x <= box.right && y >= box.top && y <= box.bottom) ?? [];
      // Where the place was empty there is nothing else to aim at, once the others have arrived there.
      if (!old) return passed >= GLIDE_MS ? undefined : { target: undefined, isDown: true };
      spot = { key, x: x - old.box.x, y: y - old.box.y };
    }
    this.series = { spot, place, at }; // also if it hits what it means: the row may glide away before the next press
    if (now.drawn.get(spot.key)?.element.contains(target)) return undefined;
    return { target: this.part(spot), spot, isDown: true };
  }

  private readonly hear = (event: Event): void => {
    if (!this.about || this.isPassingOn) return;
    const { type } = event;
    if (type === "pointerdown") {
      this.press = this.meant(event as PointerEvent);
      if (this.press) clearTimeout(this.timer);
      else this.stopAfter(Math.max(this.series ? REST_MS : 0, AIM_MS - this.passed));
    }
    const { press } = this;
    const isEnd = type === "pointerup" || type === "pointercancel";
    // A swipe began here and scrolls the page: what is pressed afterwards is what is under it then.
    if (type === "pointercancel") this.series = undefined;
    if (isEnd && !press && this.series) {
      this.series.at = performance.now();
      this.stopAfter(Math.max(REST_MS, AIM_MS - this.passed));
    }
    if (!press || (type === "pointermove" && !press.isDown)) return;
    if (isEnd) {
      press.isDown = false;
      if (this.series) this.series.at = performance.now();
      this.stopAfter(CLICK_MS);
    }
    if (press.target && !press.target.isConnected) press.target = this.part(press.spot!); // made anew, or gone
    // On a Mac the menu event comes while the button is down, so the row may have gone before it is up. The list must hear that.
    if (isEnd && !press.target) return;
    if (type === "click" && (event as MouseEvent).detail === 0) return; // by keyboard
    event.stopImmediatePropagation();
    // A swipe may begin here: it still scrolls the page. And without its `pointerdown` a mouse would have no `mousedown`.
    if (type !== "touchstart" && !(type === "pointerdown" && press.target) && event.cancelable) event.preventDefault();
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
