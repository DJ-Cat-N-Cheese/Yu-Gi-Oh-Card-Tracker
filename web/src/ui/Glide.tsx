import { Component, type ReactNode, type RefObject } from "react";

/** The neighbours are at their new place after this. Also without movement: so long a press may still mean what was there. */
export const GLIDE_MS = 200;
/** If more has gone at once, it is another list and nothing glides. */
const MOST_GONE = 12;

type Drawn = Map<unknown, { element: Element; box: DOMRect }>;

interface GlideProps {
  /** The list. Its rows are its children, or stand in parts with a `data-index`. */
  root: RefObject<HTMLElement | null>;
  /** The key of the row in this place. In parts the elements are made anew, so only the key says which is which. */
  keyAt: (place: number) => string | undefined;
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

/** Around a list: when a row goes or an empty place closes, the others glide to their new places instead of jumping. */
export class Glide extends Component<GlideProps> {
  private stop: (() => void) | undefined;

  override getSnapshotBeforeUpdate(before: GlideProps): Before | null {
    return look(before);
  }

  override componentDidUpdate(_props: GlideProps, _state: unknown, before: Before | null): void {
    const now = before && look(this.props);
    if (!now || now.list.width !== before.list.width) return;
    const gone = [...before.drawn.keys()].filter((key) => !now.drawn.has(key)).length;
    const stayed = [...now.drawn.keys()].filter((key) => before.drawn.has(key));
    if (gone > MOST_GONE || stayed.length === 0 || (gone === 0 && stayed.length === now.drawn.size && now.gaps === before.gaps)) return;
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
    this.stop?.();
    this.stop = guard(this.props.root.current!, before.drawn, now.drawn);
  }

  override componentWillUnmount(): void {
    this.stop?.();
  }

  override render(): ReactNode {
    return this.props.children;
  }
}

/** While they glide, a press counts only for a row that was at this point before too. Another one was not meant. */
function guard(root: HTMLElement, before: Drawn, now: Drawn): () => void {
  let isMeant = true;
  const until = performance.now() + GLIDE_MS;
  const down = (event: PointerEvent) => {
    const { target, clientX: x, clientY: y } = event;
    isMeant = true;
    if (performance.now() < until && target instanceof Node && root.contains(target)) {
      const [key] = [...now].find(([, { element }]) => element.contains(target)) ?? [];
      const box = before.get(key)?.box;
      isMeant = box !== undefined && x >= box.left && x <= box.right && y >= box.top && y <= box.bottom;
    }
    rest(event);
  };
  const rest = (event: Event) => {
    if (isMeant || !(event.target instanceof Node && root.contains(event.target))) return;
    event.stopImmediatePropagation();
    if (event.cancelable) event.preventDefault();
  };
  const others = ["mousedown", "touchstart", "contextmenu", "click", "auxclick"] as const;
  window.addEventListener("pointerdown", down, true);
  for (const name of others) window.addEventListener(name, rest, { capture: true, passive: false });
  const stop = () => {
    clearTimeout(timer);
    window.removeEventListener("pointerdown", down, true);
    for (const name of others) window.removeEventListener(name, rest, true);
  };
  // What belongs to a press in the last moment comes a little later.
  const timer = setTimeout(stop, GLIDE_MS + 600);
  return stop;
}
