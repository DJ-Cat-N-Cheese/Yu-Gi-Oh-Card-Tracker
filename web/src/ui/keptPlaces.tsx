import { createContext, type HTMLAttributes, type ReactElement, type ReactNode, type RefObject, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";

import { ownShown, watchOwnShown } from "../data/own";
import { Glide } from "./Glide";
import { Rest } from "./rest";

interface Rows {
  count: number;
  /** One `li` with a key of its own. */
  render: (index: number) => ReactElement;
  /** For lists whose rows can go by a press: their keys. */
  keyAt?: ((index: number) => string) | undefined;
}

type Stay = (key: string, inUse: boolean) => void;
const Staying = createContext<Stay>(() => undefined);

/**
 * For a row in one of these lists: it stays while its change is not finished, also if its data has gone. Otherwise the
 * row of the last copy would go before the answer came, and presses until then would be lost.
 */
export function useStay(key: string, inUse: boolean): void {
  const stay = useContext(Staying);
  useLayoutEffect(() => {
    if (!inUse) return;
    stay(key, true);
    return () => stay(key, false);
  }, [stay, key, inUse]);
}

interface Held {
  at: number;
  /** As it was drawn last. */
  row: ReactElement;
}

function useStayingRows({ count, render, keyAt }: Rows): Rows & { stay: Stay } {
  const [held, setHeld] = useState<ReadonlyMap<string, Held>>(new Map());
  const latest = useRef<(key: string) => Held | undefined>(undefined);
  useLayoutEffect(() => {
    latest.current = (key) => {
      const at = keyAt ? Array.from({ length: count }, (_, index) => keyAt(index)).indexOf(key) : -1;
      return at < 0 ? undefined : { at, row: render(at) };
    };
  });
  const [stay] = useState((): Stay => (key, inUse) => {
    const now = inUse ? latest.current?.(key) : undefined;
    setHeld((before) => {
      const next = new Map(before);
      if (now) next.set(key, now);
      else if (!inUse) next.delete(key);
      return next;
    });
  });
  const rows = useMemo(() => {
    if (held.size === 0 || !keyAt) return undefined;
    const keys = Array.from({ length: count }, (_, at) => keyAt(at));
    const known = new Set(keys);
    const all: { key: string; at?: number; row?: ReactElement }[] = keys.map((key, at) => ({ key, at }));
    for (const [key, { at, row }] of [...held].toSorted(([, a], [, b]) => a.at - b.at)) if (!known.has(key)) all.splice(at, 0, { key, row });
    return all;
  }, [held, count, keyAt]);
  if (!rows) return { count, render, keyAt, stay };
  return { count: rows.length, render: (at) => rows[at]!.row ?? render(rows[at]!.at!), keyAt: (at) => rows[at]!.key, stay };
}

/**
 * Nothing moves under the finger: from the first press on, the rows keep their order. The place of one that goes stays,
 * empty, until a moment after the last press or until the mouse has left the list; then the others glide there. So fast
 * presses never reach the next card, and every press means the card that is seen there. `root` belongs on the list.
 *
 * A mouse on the list holds them without a press: what another device changes must not come under it. A new row waits
 * until the mouse has left, and a row that goes leaves its place empty until then.
 */
export function useKeptPlaces(all: Rows) {
  const { count, render, keyAt, stay } = useStayingRows(all);
  const [order, setOrder] = useState<readonly string[]>();
  const root = useRef<HTMLElement>(null);
  const [gapHeight, setGapHeight] = useState(0);
  const [rest] = useState(() => new Rest(({ isOn, hasPressed, keys: read }) => {
    if (!isOn) return setOrder(undefined);
    if (!hasPressed) return;
    // Under the mouse the empty places close, but a row that has come in meanwhile still waits.
    setOrder((before) => {
      const now = read();
      const stayed = before?.filter((key) => now.includes(key)) ?? [];
      if (stayed.length === 0 || now.every((key) => stayed.includes(key))) return undefined;
      return stayed.length === before!.length ? before : stayed;
    });
  }));
  /** For every place the row that is there now. */
  const places = useMemo(() => {
    if (!order || !keyAt) return undefined;
    const rows = new Map(Array.from({ length: count }, (_, index) => [keyAt(index), index]));
    const now = order.map((key) => rows.get(key));
    // A row that comes in below all the others moves nothing, so it does not have to wait.
    const last = Math.max(-1, ...now.filter((row) => row !== undefined));
    if (last >= 0) for (let row = last + 1; row < count; row++) now.push(row);
    return now.length === count && now.every((row, at) => row === at) ? undefined : now;
  }, [order, count, keyAt]);
  // An own change shows at once: what is kept from before it would leave a renamed row's place empty and its new one
  // waiting. Only presses that take rows out keep their places, so that none of them reaches the next row.
  const own = useSyncExternalStore(watchOwnShown, ownShown);
  const [seenOwn, setSeenOwn] = useState(own);
  if (seenOwn !== own) {
    setSeenOwn(own);
    if (!rest.hasPressed) setOrder(undefined);
  }
  // Its place is kept from now on, so another one that comes in later does not push it down.
  const added = order && places ? places.slice(order.length) : [];
  if (order && added.length > 0) setOrder([...order, ...added.map((row) => keyAt!(row!))]);
  const gaps = places?.filter((row) => row === undefined).length ?? 0;
  const isKept = places !== undefined;

  const keys = () => (keyAt ? Array.from({ length: count }, (_, index) => keyAt(index)) : []);
  useLayoutEffect(() => {
    rest.sees(keys);
  });
  // Also how the timer's order ends: the next hold starts anew.
  useEffect(() => {
    if (order === undefined) rest.freed();
  }, [order, rest]);
  useEffect(() => {
    rest.changed(gaps >= 0 && isKept);
    return () => rest.stop();
  }, [rest, isKept, gaps]);

  const [lastPress] = useState(() => () => rest.last);
  const isPressed = order !== undefined;
  useEffect(() => {
    if (!isPressed) return;
    const release = () => setOrder(undefined);
    const elsewhere = ({ target }: Event) => {
      if (!(target instanceof Node && root.current?.contains(target))) release();
    };
    window.addEventListener("pointerdown", elsewhere, true);
    window.addEventListener("keydown", release, true);
    return () => {
      window.removeEventListener("pointerdown", elsewhere, true);
      window.removeEventListener("keydown", release, true);
    };
  }, [isPressed]);

  const hold = ({ pointerType }: { pointerType: string }) => {
    if (pointerType !== "mouse") return;
    rest.mouse(true);
    if (order) return;
    // As high as the empty place will be, if the row goes before it was ever pressed.
    setGapHeight(root.current?.querySelector("li")?.offsetHeight ?? 0);
    setOrder(keys());
  };

  const list: HTMLAttributes<HTMLElement> = keyAt ? {
    onPointerDownCapture: (event) => {
      const row = event.target instanceof Element && event.currentTarget.contains(event.target) ? event.target.closest("li") : null;
      if (!row) return;
      setGapHeight(row.offsetHeight);
      if (!isKept) setOrder(Array.from({ length: count }, (_, index) => keyAt(index)));
      rest.pressed(event);
    },
    onPointerUpCapture: () => rest.released(),
    onPointerCancelCapture: () => rest.released(),
    onPointerEnter: hold,
    onPointerMove: (event) => {
      hold(event);
      if (event.pointerType === "mouse") rest.moved(event.buttons);
    },
    onPointerLeave: ({ pointerType }) => {
      if (pointerType !== "mouse") return;
      rest.mouse(false);
      setOrder(undefined);
    },
  } : {};
  return {
    count: places?.length ?? count,
    render: (at: number): ReactNode => {
      const row = places ? places[at] : at;
      return row === undefined ? <li key={`gone ${order![at]}`} className="kept-place" aria-hidden="true" style={{ minHeight: gapHeight }} /> : render(row);
    },
    list,
    root,
    around: (children: ReactNode) => <Staying value={stay}>{keyAt ? <Glide root={root} lastPress={lastPress} keyAt={(at) => (places ? order![at] : at < count ? keyAt(at) : undefined)}>{children}</Glide> : children}</Staying>,
  };
}

/** A short list whose rows can go by a press. `empty`: shows once the last one has really gone. */
export function KeptList({ label, className = "list", empty, ...rows }: Rows & { label: string; className?: string; empty?: ReactNode }) {
  const { count, render, list, root, around } = useKeptPlaces(rows);
  if (count === 0 && empty) return around(empty);
  return around(<ul className={className} aria-label={label} {...list} ref={root as RefObject<HTMLUListElement | null>}>{Array.from({ length: count }, (_, at) => render(at))}</ul>);
}
