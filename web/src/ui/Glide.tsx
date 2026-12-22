import { Component, type ReactNode, type RefObject } from "react";

import type { Point } from "./rest";

/** The neighbours are at their new place after this. Also without movement: so long a press may still mean what was there. */
export const GLIDE_MS = 200;
/** Whoever aims at a neighbour needs so long to see that it has gone somewhere else. */
export const AIM_MS = 450;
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
    if (!matchMedia("(prefers-reduced-motion: reduce)").matches) {
      for (const { element, x, y } of moved) element.animate([{ transform: `translate(${x}px, ${y}px)` }, { transform: "none" }], { duration: GLIDE_MS, easing: "ease-out" });
    }
    this.guard.start(this.props.root.current!, before.drawn, now.drawn, this.props.wasHere);
  }

  override componentWillUnmount(): void {
    this.guard.stop();
  }

  override render(): ReactNode {
    return this.props.children;
  }
}

const EVENTS = ["pointerdown", "pointerup", "pointercancel", "mousedown", "touchstart", "contextmenu", "click", "auxclick"] as const;
/** The click of a finger comes a little after it was lifted. */
const CLICK_MS = 600;

/** For a moment after the rows began to glide, a press counts only for a row that was at this point before too. */
class Guard {
  private about: { root: HTMLElement; before: Drawn; now: Drawn; wasHere: GlideProps["wasHere"]; since: number } | undefined;
  /** A press that was not meant stays so until its click has passed, however long it is held. */
  private isIgnored = false;
  private timer: ReturnType<typeof setTimeout> | undefined;

  start(root: HTMLElement, before: Drawn, now: Drawn, wasHere: GlideProps["wasHere"]): void {
    this.about = { root, before, now, wasHere, since: performance.now() };
    for (const name of EVENTS) window.addEventListener(name, this.hear, { capture: true, passive: false });
    if (!this.isIgnored) this.stopAfter(AIM_MS);
  }

  stop(): void {
    clearTimeout(this.timer);
    [this.about, this.isIgnored] = [undefined, false];
    for (const name of EVENTS) window.removeEventListener(name, this.hear, true);
  }

  private stopAfter(ms: number): void {
    clearTimeout(this.timer);
    this.timer = setTimeout(() => {
      this.isIgnored = false;
      const left = this.about ? AIM_MS - (performance.now() - this.about.since) : 0; // others may glide since
      if (left > 0) this.stopAfter(left);
      else this.stop();
    }, ms);
  }

  private isMeant({ target, clientX: x, clientY: y }: PointerEvent): boolean {
    const { root, before, now, wasHere, since } = this.about!;
    if (!(target instanceof Element && root.contains(target)) || target.closest(`.${GAP}`)) return true; // an empty place means no card
    if (performance.now() - since >= (wasHere({ clientX: x, clientY: y }) ? GLIDE_MS : AIM_MS)) return true;
    const [key] = [...now].find(([, { element }]) => element.contains(target)) ?? [];
    const box = before.get(key)?.box;
    return box !== undefined && x >= box.left && x <= box.right && y >= box.top && y <= box.bottom;
  }

  private readonly hear = (event: Event): void => {
    if (!this.about) return;
    const { type } = event;
    if (type === "pointerdown") {
      this.isIgnored = !this.isMeant(event as PointerEvent);
      if (this.isIgnored) clearTimeout(this.timer);
      else this.stopAfter(Math.max(0, AIM_MS - (performance.now() - this.about.since)));
    }
    if (!this.isIgnored) return;
    if (type === "pointerup" || type === "pointercancel") {
      this.stopAfter(CLICK_MS);
      return;
    }
    if (type === "click" && (event as MouseEvent).detail === 0) return; // by keyboard
    event.stopImmediatePropagation();
    // A swipe may begin here: it still scrolls the page.
    if (type !== "touchstart" && event.cancelable) event.preventDefault();
  };
}
