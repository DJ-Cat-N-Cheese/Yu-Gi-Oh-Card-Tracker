import "./Row.css";

import { measureElement, useWindowVirtualizer, type VirtualItem } from "@tanstack/react-virtual";
import { type HTMLAttributes, type ReactElement, type ReactNode, type RefObject, useCallback, useEffect, useLayoutEffect, useState } from "react";

import { useChoice } from "../data/choice";
import { useKeptPlaces } from "./keptPlaces";

/** Where a list was, so that going back shows the same place at once. Kept while the page is open. */
const measured = new Map<string, VirtualItem[]>();
const PLAIN_UP_TO = 100;
/** How many tiles fit, so that a wall has its height at once and the place on the page can be found again. */
const NO_FIT = { width: 0, isSmall: false, columns: 0, height: 0 };
let lastFit = NO_FIT;
/** A picture with the words below it and the space to the next row. */
const heightOf = (width: number) => Math.round((width * 86) / 59) + 90;

/** The size of the pictures in every wall of cards, for the menu "What is shown" of a page. */
export function useWallSize(): [isSmall: boolean, setSmall: (isSmall: boolean) => void] {
  const [size, setSize] = useChoice("wall.pictures", "normal", ["normal", "small"]);
  return [size === "small", (isSmall) => setSize(isSmall ? "small" : "normal")];
}

interface VirtualProps {
  /** Its own for every list of the app, and the same when the list is opened again. */
  id: string;
  label: string;
  count: number;
  /** A link led to this one: the page scrolls there, also where it is not drawn yet. */
  goTo?: number | undefined;
  /** One `li` with a key of its own. */
  render: (index: number) => ReactElement;
  /** For lists whose rows can go by a press: their keys. The place of one that goes stays for a moment. */
  keyAt?: ((index: number) => string) | undefined;
  /** Shows once the last row has really gone; the list has to stay on the page until then. */
  empty?: ReactNode;
}

/** A list of `Row`s. Above 100 only those in view are in the page; the page itself scrolls. */
export function VirtualList({ rowHeight = 60, ...props }: VirtualProps & { rowHeight?: number }) {
  return <Virtual {...props} className="list" columns={1} estimate={rowHeight} />;
}

/** The same for `CardTile`s. */
export function VirtualWall(props: VirtualProps) {
  const [isSmall] = useWallSize();
  const [fit, setFit] = useState(() => (lastFit.width === window.innerWidth ? lastFit : NO_FIT));
  const isKnown = fit.columns > 0 && fit.isSmall === isSmall;
  const className = isSmall ? "wall wall--small" : "wall";
  const measure = useCallback((element: HTMLUListElement | null) => {
    if (!element) return;
    const look = () => {
      const tracks = getComputedStyle(element).gridTemplateColumns.split(" ");
      lastFit = { width: window.innerWidth, isSmall, columns: tracks.length, height: heightOf(parseFloat(tracks[0]!)) };
      setFit(lastFit);
    };
    const observer = new ResizeObserver(look);
    look();
    observer.observe(element);
    return () => observer.disconnect();
  }, [isSmall]);
  return (
    <div className="wall-place">
      {/* An empty wall of the same width says how many tiles fit; so the rule is only in the style sheet. */}
      <ul className={`${className} wall--measure`} ref={measure} aria-hidden="true" />
      {isKnown && <Virtual {...props} className={className} columns={fit.columns} estimate={fit.height} />}
    </div>
  );
}

interface Look {
  className: string;
  columns: number;
  estimate: number;
}
type InnerProps = Omit<VirtualProps, "render" | "keyAt"> & Look & { render: (index: number) => ReactNode; list: HTMLAttributes<HTMLElement>; root: RefObject<HTMLElement | null> };

function Virtual(props: VirtualProps & Look) {
  const { around, ...rows } = useKeptPlaces(props);
  const inner = { ...props, ...rows };
  if (inner.count === 0 && props.empty) return around(props.empty);
  return around(inner.count <= PLAIN_UP_TO ? <Plain {...inner} /> : <Windowed {...inner} />);
}

function Plain(props: InnerProps) {
  const { goTo, root: list } = props;
  useEffect(() => {
    if (goTo !== undefined) list.current?.children[goTo]?.scrollIntoView({ block: "center" });
  }, [goTo, list]);
  return <ul {...props.list} ref={list as RefObject<HTMLUListElement | null>} className={props.className} aria-label={props.label}>{Array.from({ length: props.count }, (_, index) => props.render(index))}</ul>;
}

function Windowed({ id, label, count, goTo, render, className, columns, estimate, list, root: place }: InnerProps) {
  const [top, setTop] = useState(0);
  const key = `${id}/${columns}`;
  // oxlint-disable-next-line react/incompatible-library -- used only here, never handed to a memoized part
  const virtualizer = useWindowVirtualizer({
    count: Math.ceil(count / columns),
    estimateSize: () => estimate,
    overscan: 4,
    scrollMargin: top,
    initialMeasurementsCache: measured.get(key) ?? [],
    // Safari sometimes reports a row that has just left the page, with a height of 0. It keeps the height it had.
    measureElement: (element, entry, instance) =>
      measureElement(element, entry, instance) || (instance.measurementsCache[Number(element.getAttribute("data-index"))]?.size ?? estimate),
  });
  // Where the list begins. It moves when something above it opens, closes or loads, and then the page gets longer or shorter.
  useLayoutEffect(() => {
    const look = () => setTop((before) => (place.current ? Math.round(place.current.getBoundingClientRect().top + window.scrollY) : before));
    const observer = new ResizeObserver(look);
    look();
    observer.observe(document.body);
    return () => observer.disconnect();
  }, [place]);
  useEffect(() => {
    if (goTo === undefined) return;
    // In the next frame, when it is known where the list begins.
    const frame = requestAnimationFrame(() => virtualizer.scrollToIndex(Math.floor(goTo / columns), { align: "center" }));
    return () => cancelAnimationFrame(frame);
  }, [goTo, columns, virtualizer]);
  useLayoutEffect(() => () => void measured.set(key, virtualizer.measurementsCache), [key, virtualizer]);

  return (
    <div {...list} ref={place as RefObject<HTMLDivElement | null>} className="virtual" role="list" aria-label={label} style={{ height: virtualizer.getTotalSize() }}>
      {virtualizer.getVirtualItems().map((row) => {
        const start = row.index * columns;
        return (
          <ul
            key={row.key}
            ref={virtualizer.measureElement}
            data-index={row.index}
            data-columns={columns}
            className={className}
            role="presentation"
            style={{ transform: `translateY(${row.start - top}px)` }}
          >
            {Array.from({ length: Math.min(columns, count - start) }, (_, index) => render(start + index))}
          </ul>
        );
      })}
    </div>
  );
}
