import "./CardTile.css";

import { type HTMLAttributes, type ReactNode, type RefCallback, useRef, useState } from "react";
import { Link } from "./Link";

import type { CopySummary } from "../data/copies";
import type { Rarity } from "../data/library";
import type { PriceValue } from "../data/money";
import { FlagsBesidePrice, LanguageFlags, type OwnScans, ScansMark, SharedMarks } from "./CopyMarks";
import { Tick } from "./Field";
import { cardOfAddress } from "./summary/card";
import { counted } from "./Figures";
import { Icon } from "./Icon";
import { Price } from "./Price";
import { RarityStamp } from "./Rarity";
import { useSharpPicture } from "./sharpPicture";
import { useHold } from "./useHold";
import { useFailedPictures } from "./failedPicture";

/** Tiles side by side, as many as fit; three on a phone. */
export function Wall({ label, children }: { label: string; children: ReactNode }) {
  return <ul className="wall" aria-label={label}>{children}</ul>;
}

export interface CardTileProps {
  name: string;
  to: string;
  picture: string | undefined;
  /** Number of copies. Undefined where that is no question, 0 shows the card in grey, from 2 on there is a badge. */
  count?: number | undefined;
  rarity?: Rarity | undefined;
  price?: PriceValue | undefined;
  showPrice?: boolean;
  /** Set code. */
  code?: string | undefined;
  /** The copies behind the tile: their languages, and what is unusual about them. */
  copies?: CopySummary | undefined;
  /** Their own scans. */
  scans?: OwnScans | undefined;
  /** In select mode a press ticks the card instead of opening it. */
  select?: { checked: boolean; some?: boolean; onChange: (checked: boolean) => void } | undefined;
  /** A press does this instead of opening the card, which a button on the picture does then. `label` says what: "Add ...". */
  press?: { label: string; run: () => void } | undefined;
  /** A minus beside the number of copies takes one of them out. `label` says what: "Remove one ...". */
  take?: { label: string; run: () => void } | undefined;
  /** A plus on the picture that leads to adding this one. `label` says what: "Add ...". */
  add?: { label: string; to: string } | undefined;
  /** Type, race and level, if that was chosen. */
  facts?: string | undefined;
  /** `PlacesOf` these copies, on the picture while the mouse or the keyboard is on the tile. */
  place?: ReactNode;
  onHold?: ((element: HTMLElement) => void) | undefined;
  /** From `useDrag`, where the tile can be put somewhere else. */
  drag?: HTMLAttributes<HTMLElement> & { ref?: RefCallback<HTMLElement> };
  /** The first tiles of a page load at once, the others when they come near. */
  first?: boolean;
}

/** A card. The card itself is the tile; there is no box around it. */
export function CardTile({ name, to, picture, count, rarity, price, showPrice = true, code, copies, scans, select, press, take, add, facts, place, onHold, drag, first = false }: CardTileProps) {
  const [failed, fail] = useFailedPictures();
  const shown = picture !== undefined && !failed.has(picture);
  const image = useRef<HTMLImageElement>(null);
  const address = useSharpPicture(shown ? picture : undefined, image);
  const hold = useHold(onHold);
  // Once pressed it stays, also at 0: the next quick press would otherwise reach the card below, and add one.
  const [taken, setTaken] = useState(false);
  const takes = take !== undefined && !select && count !== undefined && (count > 0 || taken);
  // Everything in words, one line for each kind of copy.
  const tip = [[code, rarity?.known && rarity.label].filter(Boolean).join(", "), ...(copies?.words ?? [])].filter(Boolean).join("\n");
  const ownScans = scans && scans.count > 0 && <span className="marks tile-scans"><ScansMark scans={scans} /></span>;
  // Without a printing the languages stand beside the price.
  const isOneLine = !code && !rarity;
  const flags = copies && copies.languages.length > 0 && (isOneLine ? <FlagsBesidePrice languages={copies.languages} /> : <LanguageFlags languages={copies.languages} />);
  const inside = (
    <>
      <span className={shown ? "art" : "art art--none"}>
        {shown ? <img ref={image} src={address} alt="" loading={first ? "eager" : "lazy"} decoding="async" draggable={false} onError={() => fail(picture)} /> : <span aria-hidden="true">{name}</span>}
        {copies && <SharedMarks marks={copies.marks} />}
      </span>
      {count !== undefined && (count > 0 || takes) && (
        <span className={count > 1 || takes ? "count" : "sr"}>{(count > 1 || takes) && <span aria-hidden="true">{count}</span>}<span className="sr">{counted(count, "copy")}</span></span>
      )}
      <span className="name">{name}</span>
    </>
  );
  return (
    // oxlint-disable-next-line jsx-a11y/no-redundant-roles -- in a long list the row stands in a part without a role
    <li role="listitem" className={`tile${count === 0 ? " tile--missing" : ""}${takes ? " tile--takes" : ""}`} data-tip={tip || undefined} data-card={cardOfAddress(to)} {...hold} {...drag}>
      {select ? (
        <label className="tile-open">
          <Tick name={name} {...select} bare />
          {inside}
        </label>
      ) : press ? (
        <>
          <button type="button" className="tile-open" onClick={press.run}><span className="sr">{press.label}</span><span className="tile-inside" aria-hidden="true">{inside}</span></button>
          <span className="tile-corner"><Link className="tile-look" to={to} aria-label={`Open ${name}`} data-tip="Open the card"><Icon name="expand" /></Link></span>
        </>
      ) : (
        <Link className="tile-open" to={to} grows draggable={false}>{inside}</Link>
      )}
      {takes && <button type="button" className="tile-take" aria-label={take.label} data-tip="Take one out" onClick={() => { setTaken(true); take.run(); }}><Icon name="minus" /></button>}
      {add && !select && <Link className="tile-add" to={add.to} aria-label={add.label} data-tip="Add a copy"><Icon name="plus" /></Link>}
      {place && !select && <span className="tile-corner tile-corner--place">{place}</span>}
      {facts && <span className="tile-facts">{facts}</span>}
      <span className={isOneLine ? "meta meta--one" : "meta"}>
        {count === 0 && <span className="sr">Not owned</span>}
        {rarity ? <RarityStamp rarity={rarity} room="fits" /> : isOneLine && <>{flags}{ownScans}</>}
        {showPrice && <Price price={price} narrow />}
      </span>
      {!isOneLine && (code || flags || ownScans) && <span className="code">{flags}{code && <span>{code}</span>}{ownScans}</span>}
    </li>
  );
}
