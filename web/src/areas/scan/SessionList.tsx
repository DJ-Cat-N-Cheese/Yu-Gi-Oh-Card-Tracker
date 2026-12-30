import { createContext, memo, type RefObject, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";

import type { Library } from "../../data/library";
import type { Item } from "../../data/scan";
import { Button } from "../../ui/Button";
import { Glide } from "../../ui/Glide";
import { MenuButton } from "../../ui/Menu";
import { Row, Thumb } from "../../ui/Row";
import { ItemDoubt, ItemMarks, ItemPrinting, ItemProduct, ItemThumb, itemWords, SeenAgain } from "./ItemRow";
import { laying, type Laying, useLaying } from "./laying";
import { ago, agreed, canAgree, canSayFrom, doubtOf, nameOrState, packName, type Run, type SessionLine, sessionLines } from "./list";
import { rightClick } from "./rightClick";
import { useNow } from "./useNow";

const AT_ONCE = 60; // rows; more come as somebody scrolls

export interface RowActions {
  onChange: (item: Item) => void;
  onRemove: (item: Item) => void;
  onAgain: (item: Item) => void;
  onFrom: (item: Item) => void;
  onAgree: (item: Item) => void;
  /** `again`: the time it was seen again that was this copy. */
  onOneMore: (item: Item & { again?: string | null }) => void;
  onTick: (item: Item) => void;
}
type Entry = SessionLine<Laying> | { head: Run<Laying> };
interface SessionListProps extends RowActions {
  /** In the order they were laid down. */
  items: readonly Item[];
  library: Library | undefined;
  /** What is selected, only while somebody selects. */
  ticked: ReadonlySet<string> | undefined;
  /** Another line turned out to be this card: it lights up once. */
  joined: { id: string; at: number } | undefined;
}

/** Every card of the session, the last one first. Each has its line from the moment its picture is taken, and keeps its place. */
export function SessionList({ items, library, ticked, joined, ...actions }: SessionListProps) {
  const [shown, setShown] = useState(AT_ONCE);
  const list = useRef<HTMLUListElement>(null);
  const [end, setEnd] = useState<HTMLLIElement | null>(null);
  const steady = useSteady(actions);
  const waiting = useWaiting(items);
  const hasPacks = items.some(({ product }) => product);
  const lines = useMemo(
    (): Entry[] => sessionLines(items, waiting, (id) => laying.keyOf(id), (key) => laying.placeOf(key)).flatMap((head) => [...(hasPacks ? [{ head }] : []), ...head.lines]),
    [items, waiting, hasPacks],
  );
  const isHeld = useHeld(list);
  useEffect(() => {
    if (!end) return;
    const observer = new IntersectionObserver(([entry]) => entry?.isIntersecting && setShown((now) => now + AT_ONCE), { rootMargin: "600px" });
    observer.observe(end);
    return () => observer.disconnect();
  }, [end]);
  // What is there when the page opens does not come in.
  const [isLive, setIsLive] = useState(false);
  useEffect(() => {
    const frame = requestAnimationFrame(() => setIsLive(true));
    return () => cancelAnimationFrame(frame);
  }, []);
  const now = useNow(1000);
  return (
    <Now value={now}>
      {/* Every card has to show at once, so nothing waits here; but a press just after one came in means what was seen. */}
      <Glide root={list} keyAt={() => undefined} lastPress={() => undefined} isStill={isHeld}>
      <ul ref={list} className={isLive ? "list scan-list scan-list--live" : "list scan-list"} aria-label="Cards of this session">
        {/* In one row of siblings, so that a line is the same one before and after the session has its card. */}
        {lines.slice(0, shown).map((line) => ("head" in line
          ? <li key={`pack ${line.head.key}`} className="scan-list-pack"><h3>{packName(line.head)} <small>{line.head.name}</small></h3></li>
          : (
              <Line
                key={line.item ? laying.keyOf(line.item.id) : line.waiting!.key} {...line} library={library} inPack={hasPacks}
                lit={line.item !== undefined && joined?.id === line.item.id} ticked={line.item && !line.item.filed ? ticked?.has(line.item.id) : undefined} actions={steady}
              />
            )))}
        {lines.length > shown && <li key={`more ${shown}`} ref={setEnd} className="scan-list-end" aria-hidden="true" />}
      </ul>
      </Glide>
    </Now>
  );
}
const Now = createContext(0);

/** Cards that were laid down and are not among `items` yet. */
export function useWaiting(items: readonly Item[]): readonly Laying[] {
  const all = useLaying();
  const [waiting, there] = useMemo(() => {
    const known = new Set(items.map(({ id }) => laying.keyOf(id)));
    return [all.filter(({ key }) => !known.has(key)), all.filter(({ key }) => known.has(key)).map(({ key }) => key).join("\n")];
  }, [items, all]);
  useEffect(() => {
    if (there) there.split("\n").forEach((key) => laying.gone(key));
  }, [there]);
  return waiting;
}

interface LineProps {
  /** Without it the picture is on its way, and `waiting` says what is known. */
  item?: Item;
  waiting?: Laying;
  number: number;
  library: Library | undefined;
  inPack: boolean;
  lit: boolean;
  ticked: boolean | undefined;
  actions: RowActions;
}
const READING = { state: "reading", question: null } as const;
const Line = memo(function Line({ item, waiting, number, library, inPack, lit, ticked, actions }: LineProps) {
  const { onChange, onRemove, onAgain, onFrom, onAgree, onOneMore, onTick } = actions;
  if (!item) return <Row before={<><Number value={number} /><Thumb picture={waiting?.picture} /></>} title={waiting?.item ? "Being read" : "Sending picture"} detail={waiting?.item ? "Picture received" : "Keep this tab open"} figure={<ItemDoubt item={READING} />} actions={<span className="scan-no-menu" />} />;
  const name = nameOrState(item);
  const fits = item.set_code === null ? item.fits : null;
  const unread = item.state === "needs_review" && item.card_id === null;
  return (
    <Row
      state={lit ? "joined" : undefined}
      before={<><Number value={number} /><ItemThumb item={item} /></>} title={name} tip={itemWords(item)} mouse={rightClick(() => onRemove(item))}
      {...(ticked === undefined ? { onOpen: () => onChange(item) } : { select: { name, checked: ticked, onChange: () => onTick(item) } })}
      detail={unread ? "Choose the card" : (
        <>
          {!fits && <ItemPrinting item={item} library={library} />}{" "}
          {item.fits && <span className="scan-fits">{agreed(item, library?.vocabulary.languages)}?</span>}{" "}
          <ItemMarks item={item} library={library} place={item.position !== null} /> <ItemProduct item={item} inPack={inPack} onChange={() => onFrom(item)} />{" "}
          <SeenAgain item={item} onOneMore={() => onOneMore({ ...item, again: item.seen_again })} />
        </>
      )}
      figure={canAgree(item) ? <Agree item={item} library={library} onAgree={() => onAgree(item)} /> : doubtOf(item) ? <ItemDoubt item={item} /> : <Ago at={item.created_at} />}
      actions={
        <MenuButton
          label={`More for ${item.name ?? "this card"}`} entries={[
            { label: unread ? "Choose the card" : "Look and change", icon: "edit", onSelect: () => onChange(item) },
            ...(item.state === "needs_review" ? [{ label: "Answer in Review", icon: "check" as const, to: `/review?card=${item.id}` }] : []),
            ...(item.state === "needs_review" ? [{ label: "Take it again", hint: "This line goes, lay the card down once more", icon: "camera" as const, onSelect: () => onAgain(item) }] : []),
            ...(canSayFrom(item) ? [{ label: "From which product", icon: "sealed" as const, onSelect: () => onFrom(item) }] : []),
            { label: "Remove", ...(item.filed && { hint: "From the collection too" }), icon: "trash", danger: true, onSelect: () => onRemove(item) },
          ]}
        />
      }
    />
  );
});

/** The how manyth card of the session it is, in the order of laying down. */
const Number = ({ value }: { value: number }) => <small className="scan-number">{value}</small>;

/** One press says yes to the only printing that goes with what was read. If more is open, the line asks the rest instead. */
function Agree({ item, library, onAgree }: { item: Item; library: Library | undefined; onAgree: () => void }) {
  return <Button small aria-label={`Yes, ${item.name ?? "this card"} is ${agreed({ ...item, set_code: null }, library?.vocabulary.languages)}`} onClick={onAgree}>Yes</Button>;
}

const Ago = ({ at }: { at: string }) => <small>{ago(at, useContext(Now))}</small>;

/** The same functions at every drawing, so that a line is only drawn again when its card changed. */
function useSteady(actions: RowActions): RowActions {
  const latest = useRef(actions);
  useLayoutEffect(() => {
    latest.current = actions;
  });
  const call = (name: keyof RowActions) => (item: Item) => latest.current[name](item);
  // oxlint-disable-next-line react/hook-use-state -- made once, never set
  const [steady] = useState((): RowActions => ({ onChange: call("onChange"), onRemove: call("onRemove"), onAgain: call("onAgain"), onFrom: call("onFrom"), onAgree: call("onAgree"), onOneMore: call("onOneMore"), onTick: call("onTick") }));
  return steady;
}

/**
 * Whoever has scrolled down keeps the line they look at, whatever comes in above it. At the top the new cards are seen.
 * Works for a list that scrolls itself and, on a phone, for one that scrolls with the page. Safari does not do it.
 */
function useHeld(list: RefObject<HTMLUListElement | null>): () => boolean {
  const held = useRef<{ row: Element; at: number }>(undefined);
  const look = useCallback(() => {
    const element = list.current;
    if (!element) return;
    const { top } = element.getBoundingClientRect();
    const isScrolled = element.scrollTop > 4 || top < -4;
    const row = isScrolled ? firstBelow(element.children, Math.max(0, top)) : undefined;
    held.current = row && { row, at: placeIn(element, row) };
  }, [list]);
  useLayoutEffect(() => {
    const element = list.current;
    const before = held.current;
    if (element && before?.row.isConnected) {
      const moved = placeIn(element, before.row) - before.at;
      if (Math.abs(moved) >= 1) {
        if (getComputedStyle(element).overflowY === "visible") window.scrollBy({ top: moved, behavior: "instant" });
        else element.scrollBy({ top: moved, behavior: "instant" });
      }
    }
    look();
  });
  useEffect(() => {
    const element = list.current;
    element?.addEventListener("scroll", look, { passive: true });
    window.addEventListener("scroll", look, { passive: true });
    return () => {
      element?.removeEventListener("scroll", look);
      window.removeEventListener("scroll", look);
    };
  }, [list, look]);
  const [isHeld] = useState(() => () => held.current !== undefined);
  return isHeld;
}

const placeIn = (list: Element, row: Element): number => row.getBoundingClientRect().top - list.getBoundingClientRect().top + list.scrollTop;

/** The first row that reaches below `edge`. The rows stand one below the other, so half of them need no look each time. */
function firstBelow(rows: HTMLCollection, edge: number): Element | undefined {
  let [from, to] = [0, rows.length];
  while (from < to) {
    const middle = (from + to) >> 1;
    if (rows[middle]!.getBoundingClientRect().bottom > edge) to = middle;
    else from = middle + 1;
  }
  return rows[from];
}
