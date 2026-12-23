import { type ReactNode, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";

import { cardsOf } from "../../data/scan";
import { type Pack, packName } from "./list";

/** So many cards are all in the page. Above that only those of the packs near the screen are. */
const PLAIN_UP_TO = 100;
/** The height of each pack that was there, by look and width, so that the page keeps its length. */
const heights = new Map<string, number>();
/** Of the first pack that was measured: how many cards stand in a row, and how high a row is with the space below it. It stays, because a
 * place above the screen that changes its height moves what is on it. */
const rows = new Map<string, { columns: number; height: number; gap: number }>();
const FIRST_GUESS = { columns: 1, height: 60, gap: 0 };

function heightOf(count: number, at: string): number {
  const { columns, height, gap } = rows.get(at) ?? FIRST_GUESS;
  return Math.ceil(count / columns) * height - gap;
}

function measure(at: string, element: Element, height: number, count: number): void {
  const wall = element.querySelector(".wall");
  const style = wall && getComputedStyle(wall);
  const columns = style ? style.gridTemplateColumns.split(" ").length : 1;
  const gap = style ? parseFloat(style.rowGap) || 0 : 0;
  rows.set(at, { columns, gap, height: (height + gap) / Math.ceil(count / columns) });
}

interface PacksProps {
  packs: readonly Pack[];
  look: string;
  children: (pack: Pack, label: string) => ReactNode;
}

export function Packs({ packs, look, children }: PacksProps) {
  const [, setMeasured] = useState(false); // then the places of the others get their height
  const onMeasured = useCallback(() => setMeasured(true), []);
  const all = packs.reduce((sum, { groups }) => sum + groups.length, 0) <= PLAIN_UP_TO;
  return (
    <div className="scan-packs">
      {packs.map((pack, index) => {
        const label = [packName(pack), pack.name].filter(Boolean).join(", ");
        return (
          <section key={pack.key} className="scan-pack" aria-label={label}>
            <h2>{packName(pack)} <small>{[pack.name, cardsOf(pack.groups.reduce((sum, group) => sum + group.items.length, 0))].filter(Boolean).join(" · ")}</small></h2>
            {all ? children(pack, label) : <Near key={look} name={pack.key} look={look} count={pack.groups.length} first={index === 0} onMeasured={onMeasured}>{() => children(pack, label)}</Near>}
          </section>
        );
      })}
    </div>
  );
}

interface NearProps {
  name: string;
  look: string;
  count: number;
  first: boolean;
  onMeasured: () => void;
  children: () => ReactNode;
}

/** Its cards while it is near the screen, else a place of the same height. */
function Near({ name, look, count, first, onMeasured, children }: NearProps) {
  const place = useRef<HTMLDivElement>(null);
  const [near, setNear] = useState(first);
  const at = `${look} ${window.innerWidth}`;
  const key = `${at} ${name} ${count}`;
  useEffect(() => {
    const element = place.current!;
    const observer = new IntersectionObserver((entries) => {
      const isNear = entries.at(-1)!.isIntersecting;
      if (isNear || !element.contains(document.activeElement)) setNear(isNear); // whoever stands in it with the keyboard keeps the place
    }, { rootMargin: "100% 0px" });
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  useLayoutEffect(() => {
    if (!near) return;
    const observer = new ResizeObserver(([entry]) => {
      const height = entry!.contentRect.height;
      if (height === 0) return;
      heights.set(key, height);
      if (rows.has(at)) return;
      measure(at, entry!.target, height, count);
      onMeasured();
    });
    observer.observe(place.current!);
    return () => observer.disconnect();
  }, [near, key, at, count, onMeasured]);
  return <div ref={place} className="scan-pack-cards" style={near ? undefined : { height: heights.get(key) ?? heightOf(count, at) }}>{near && children()}</div>;
}
