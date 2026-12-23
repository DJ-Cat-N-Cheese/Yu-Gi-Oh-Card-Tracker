import "./NowAfter.css";

import { cardPicture } from "../data/addresses";
import { BeforeAfter } from "./BeforeAfter";
import { changedPart } from "./changedPart";

/** Artworks by their numbers, or in words if they are not known. */
export interface Pictures {
  pictures: readonly number[];
  text?: string;
  /** Further ones that are chosen here, and how many there are to choose from: all have their place from the start, so
   * that nothing below moves under the finger. */
  choice?: { chosen: readonly number[]; of: number };
}

/** One value that changes. Without `from` it is new, without `to` it goes away. */
export interface NowThen {
  /** Set code, Rarity, Text … */
  name: string;
  /** What it belongs to, if there are several in one list. */
  of?: string;
  from?: string | Pictures;
  to?: string | Pictures;
  /** The part that differs is marked: for codes, names and texts, where it can be one letter. */
  marks?: boolean;
  /** `and 11 more`: this one stands for others. */
  more?: string;
}

/** What an answer leads to. With several to choose from each has its own. */
export interface Outcome {
  /** The answer it belongs to, if its values do not say it. */
  title?: string;
  changes: readonly NowThen[];
}

/** `Set code  DS12-E002 → DS12-EN002`, one line for each value that changes. */
export function NowAfter({ outcomes }: { outcomes: readonly Outcome[] }) {
  return (
    <span className="now-after">
      {outcomes.map(({ title, changes }, at) => (
        <span key={at} className="now-after-one">
          {title ? <span className="now-after-wide">{title}</span> : at > 0 && <span className="now-after-wide">or</span>}
          {changes.map((change, number) => <Line key={number} {...change} />)}
        </span>
      ))}
    </span>
  );
}

function Line({ name, of, from, to, marks, more }: NowThen) {
  const parts = marks && typeof from === "string" && typeof to === "string" ? changedPart(from, to) : undefined;
  return (
    <span className="now-after-line">
      {of && <span className="now-after-wide">{of}</span>}
      <span className="now-after-name">{name}</span>
      <span>
        <BeforeAfter {...(from !== undefined && { before: <Side value={from} parts={parts?.from} /> })} {...(to !== undefined && { after: <Side value={to} parts={parts?.to} /> })} />
        {more && <span className="now-after-more">{more}</span>}
      </span>
    </span>
  );
}

function Side({ value, parts }: { value: string | Pictures; parts: readonly [string, string, string] | undefined }) {
  if (typeof value !== "string") {
    return (
      <span className="now-after-pictures">
        {value.pictures.map((id) => <SmallCard key={id} id={id} />)}
        {value.pictures.length > 0 && <span className="sr">{value.pictures.length} {value.pictures.length === 1 ? "artwork" : "artworks"} </span>}
        {value.text && <span>{value.text}</span>}
        {value.choice && <Choice {...value.choice} />}
      </span>
    );
  }
  if (!parts?.[1] || (!parts[0] && !parts[2])) return value; // nothing differs, or all of it does
  // In one piece for screen readers, which would stop at the mark.
  return <><span className="sr">{value}</span><span aria-hidden="true">{parts[0]}<mark>{parts[1]}</mark>{parts[2]}</span></>;
}


const SmallCard = ({ id }: { id: number }) => <img src={cardPicture(id)} alt="" loading="lazy" decoding="async" />;

function Choice({ chosen, of }: { chosen: readonly number[]; of: number }) {
  return (
    <span className="now-after-choice">
      <span className="now-after-pictures">
        {chosen.length > 0 && <span className="sr"> and {chosen.length} more </span>}
        {chosen.map((id) => <SmallCard key={id} id={id} />)}
        {Array.from({ length: of - chosen.length }, (_, at) => <span key={`place-${at}`} className="now-after-place" />)}
      </span>
      <span className={chosen.length > 0 ? "now-after-hidden" : undefined}>and the one you choose</span>
    </span>
  );
}
