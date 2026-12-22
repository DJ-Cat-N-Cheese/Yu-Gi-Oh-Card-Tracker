import { type ReactNode, useState } from "react";

import { cardAddress } from "../../data/addresses";
import { keyOf } from "../../data/collectionChange";
import { copyWords } from "../../data/copies";
import { type Library, printingName, traitsOf } from "../../data/library";
import { positionWords, readSlot, slotName } from "../../data/positions";
import type { PictureOverview } from "../../data/query/pictures";
import { rowPicture } from "../../data/rowPicture";
import { Button, IconButton } from "../../ui/Button";
import { useDrag, useDrop } from "../../ui/dnd/Places";
import { counted } from "../../ui/Figures";
import { Icon } from "../../ui/Icon";
import { Link } from "../../ui/Link";
import { MenuAt } from "../../ui/Menu";
import { useMedia } from "../../ui/useMedia";
import type { Binder } from "./layout";

interface BinderPagesProps {
  library: Library;
  overview: PictureOverview | undefined;
  binder: Binder;
  /** The stacks by slot. */
  slots: ReadonlyMap<string, number[]>;
  /** Those that are in the binder, but in no slot of it. */
  without: number[];
  /** The place that a link named. */
  at: string | null;
  page: string | null;
  onPage: (page: number) => void;
  /** With a search or filter the stacks it finds; the others are faded. */
  matching: ReadonlySet<number> | undefined;
  /** The search names a page or slot: it opens there. */
  byPlace: boolean;
  /** While moving: what was tapped. */
  picked: ReadonlySet<string> | undefined;
  onPick: (keys: string[], on: boolean) => void;
  onPlace: (slot: string, anchor: HTMLElement) => void;
  onFill: () => void;
}

const WITHOUT_AT_ONCE = 24;
const PAGES_NAMED = 12;

/** The pages of a binder, two beside each other where there is room. A tap opens the card; while moving it takes the card, then the place. */
export function BinderPages(props: BinderPagesProps) {
  const { library, binder, slots, without, at, matching, byPlace, picked, onPage, onFill } = props;
  const spread = useMedia("(min-width: 1100px)") && binder.pages > 1;
  const [all, setAll] = useState(false);
  const foundPages = matching && [...new Set([...slots].filter(([, stacks]) => stacks.some((stack) => matching.has(stack))).map(([slot]) => readSlot(slot)!.page))].toSorted((a, b) => a - b);
  const wanted = Number(props.page) || readSlot(at)?.page || (byPlace ? foundPages?.[0] : undefined) || 1;
  const now = Math.min(Math.max(1, Math.trunc(wanted)), binder.pages);
  const left = spread ? now - ((now - 1) % 2) : now;
  const step = spread ? 2 : 1;
  const shown = [left, left + 1].slice(0, step).filter((page) => page <= binder.pages);
  const pager = (
    <>
      <Turn icon="back" label="Previous page" to={left - step} pages={binder.pages} onPage={onPage} />
      <PageNumber shown={shown} pages={binder.pages} onPage={onPage} />
      <Turn icon="forward" label="Next page" to={left + step} pages={binder.pages} onPage={onPage} />
    </>
  );
  const found = foundPages && (
    <span className="storage-found">
      <span role="status">{matching.size === 0 ? "No card matches" : `${counted(matching.size, "card")} found`}</span>
      {foundPages.slice(0, PAGES_NAMED).map((page) => <Button key={page} small look={shown.includes(page) ? "confirm" : "quiet"} onClick={() => onPage(page)}>Page {page}</Button>)}
      {foundPages.length > PAGES_NAMED && `and ${foundPages.length - PAGES_NAMED} more pages`}
    </span>
  );
  return (
    <div className="storage-binder">
      {(spread || foundPages) && <div className="storage-pager">{spread && pager}{found}</div>}
      <div className={spread ? "storage-book storage-book--spread" : "storage-book"}>
        {shown.map((page) => (
          <section key={page} className="storage-page" aria-label={`Page ${page}`}>
            {spread ? <small>Page {page}</small> : <div className="storage-pager storage-pager--page">{pager}</div>}
            <ul style={{ gridTemplateColumns: `repeat(${binder.cols}, minmax(0, 1fr))` }}>
              {Array.from({ length: binder.rows * binder.cols }, (_, index) => slotName({ page, slot: index + 1 })).map((slot) => <SlotPlace key={slot} slot={slot} {...props} />)}
            </ul>
          </section>
        ))}
      </div>
      {without.length > 0 && (
        <section className="storage-without" aria-labelledby="storage-without">
          <div className="storage-without-head">
            <h2 id="storage-without">{counted(without.length, "card")} without a slot</h2>
            <Button small onClick={onFill}>Fill free slots in order</Button>
          </div>
          <p className="small">{picked ? "Tap a card, then a slot." : "Drag a card into a slot, or press Move."}</p>
          <ul className="storage-loose" aria-label="Without a slot">
            {(all ? without : without.slice(0, WITHOUT_AT_ONCE)).map((stack) => {
              const key = keyOf(library.collection!, stack);
              return <Loose key={key} stack={stack} item={key} {...props} />;
            })}
          </ul>
          {!all && without.length > WITHOUT_AT_ONCE && <Button small look="quiet" onClick={() => setAll(true)}>Show all {without.length}</Button>}
        </section>
      )}
    </div>
  );
}

function Turn({ icon, label, to, pages, onPage }: { icon: "back" | "forward"; label: string; to: number; pages: number; onPage: (page: number) => void }) {
  const possible = to >= 1 && to <= pages;
  // A lifted card that rests here turns the page.
  return <span {...useDrop(`page:${to}`, !possible)}><IconButton icon={icon} label={label} disabled={!possible} onClick={() => onPage(to)} /></span>;
}

function PageNumber({ shown, pages, onPage }: { shown: number[]; pages: number; onPage: (page: number) => void }) {
  const [typed, setTyped] = useState<string>();
  const [first = 1, second] = shown;
  const commit = () => {
    if (typed !== undefined && /^\d+$/.test(typed.trim())) onPage(Math.min(pages, Math.max(1, Number(typed))));
    setTyped(undefined);
  };
  return (
    <span className="storage-number">
      {second === undefined ? "Page" : "Pages"}
      <input
        className="stepper-input"
        inputMode="numeric"
        autoComplete="off"
        aria-label={`Page, 1 to ${pages}`}
        value={typed ?? first}
        onFocus={(event) => event.target.select()}
        onChange={(event) => setTyped(event.target.value)}
        onBlur={commit}
        onKeyDown={(event) => event.key === "Enter" && commit()}
      />
      <span>{second !== undefined && <>and <b>{second}</b> </>}of {pages}</span>
    </span>
  );
}

/** What the picture of a stack shows and says. */
function pictureOf(library: Library, overview: PictureOverview | undefined, stack: number) {
  const { printings, stacks, cards, rarities } = library;
  const printing = stacks.printing[stack]!;
  const card = printings.card[printing]!;
  const quantity = stacks.quantity[stack]!;
  const { language, condition, firstEdition, limited = false } = traitsOf(library, stack);
  const name = cards.name[card]!;
  return {
    name,
    quantity,
    to: cardAddress(cards.id[card]!, printingName(library, printing)),
    address: rowPicture(library, overview, card, printing, [stack], { asCard: false, ownScans: false }).address,
    tip: `${name}\n${stacks.code[stack]!}, ${rarities[printings.rarity[printing]!]!.label}\n${quantity > 1 ? `${quantity} x ` : ""}${copyWords({ language, condition, firstEdition, limited })}`,
  };
}

function Face({ address, name, quantity }: { address: string | undefined; name: string; quantity: number }) {
  const [failed, setFailed] = useState<string>();
  const shown = address !== undefined && address !== failed;
  return (
    <>
      <span className={shown ? "art" : "art art--none"}>
        {shown ? <img src={address} alt="" loading="lazy" decoding="async" draggable={false} onError={() => setFailed(address)} /> : <span aria-hidden="true">{name}</span>}
      </span>
      {quantity > 1 && <span className="count" aria-hidden="true">{quantity}</span>}
    </>
  );
}

const classes = (...names: (string | false | undefined)[]): string => names.filter(Boolean).join(" ");

function SlotPlace({ slot, library, overview, slots, at, matching, picked, onPick, onPlace }: BinderPagesProps & { slot: string }) {
  const [anchor, setAnchor] = useState<HTMLElement | null>(null);
  const stacks = slots.get(slot) ?? [];
  const keys = stacks.map((stack) => keyOf(library.collection!, stack));
  const { ref, ...over } = useDrop(`slot:${slot}`);
  const drag = useDrag(picked || stacks.length !== 1 ? undefined : keys[0]);
  const target = readSlot(at);
  const here = target !== undefined && slotName(target) === slot;
  const isPicked = keys.some((key) => picked?.has(key));
  const moving = picked !== undefined && picked.size > 0;
  const words = positionWords(slot);
  const [first, ...others] = stacks.map((stack) => pictureOf(library, overview, stack));
  let inside: ReactNode;
  if (!first) {
    inside = moving
      ? <button type="button" className="tile-open" aria-label={`Put it in ${words.toLowerCase()}`} onClick={(event) => onPlace(slot, event.currentTarget)}><Icon name="plus" /><small aria-hidden="true">{slot}</small></button>
      : <span className="tile-open"><span className="sr">{words}, empty</span><small aria-hidden="true">{slot}</small></span>;
  } else {
    const label = `${words}: ${[first, ...others].map((one) => `${one.name}, ${counted(one.quantity, "copy")}`).join("; ")}`;
    const look = (
      <>
        <Face name={first.name} address={first.address} quantity={[first, ...others].reduce((sum, one) => sum + one.quantity, 0)} />
        {others.length > 0 && <span className="storage-several" aria-hidden="true">{stacks.length} kinds</span>}
      </>
    );
    inside = picked
      ? <button type="button" className="tile-open" aria-pressed={isPicked} aria-label={label} onClick={(event) => (moving && !isPicked ? onPlace(slot, event.currentTarget) : onPick(keys, !isPicked))}>{look}</button>
      : others.length === 0
        ? <Link className="tile-open" to={first.to} aria-label={label} draggable={false}>{look}</Link>
        : <button type="button" className="tile-open" aria-label={label} aria-haspopup="menu" onClick={(event) => setAnchor(event.currentTarget)}>{look}</button>;
  }
  return (
    <li
      className={classes("storage-slot tile", !first && "storage-empty", here && "storage-here", isPicked && "storage-picked", first && matching && !stacks.some((stack) => matching.has(stack)) && "storage-faded")}
      data-slot={slot}
      data-tip={first && [words, first.tip, ...others.map((one) => one.tip)].join("\n")}
      ref={ref}
      {...over}
    >
      <div {...drag}>{inside}</div>
      <MenuAt anchor={anchor} label={words} entries={[first, ...others].filter((one) => one !== undefined).map((one) => ({ label: one.name, hint: counted(one.quantity, "copy"), icon: "cards", to: one.to }))} onClose={() => setAnchor(null)} />
    </li>
  );
}

function Loose({ stack, item, library, overview, matching, picked, onPick }: BinderPagesProps & { stack: number; item: string }) {
  const { tip, name, address, quantity, to } = pictureOf(library, overview, stack);
  const isPicked = picked?.has(item) ?? false;
  const drag = useDrag(picked ? undefined : item);
  const look = <><Face name={name} address={address} quantity={quantity} />{quantity > 1 && <span className="sr">{counted(quantity, "copy")}</span>}<span className="name">{name}</span></>;
  return (
    <li className={classes("storage-slot tile", isPicked && "storage-picked", matching && !matching.has(stack) && "storage-faded")} data-tip={tip}>
      <div {...drag}>
        {picked ? <button type="button" className="tile-open" aria-pressed={isPicked} onClick={() => onPick([item], !isPicked)}>{look}</button> : <Link className="tile-open" to={to} draggable={false}>{look}</Link>}
      </div>
    </li>
  );
}
