import { useMemo, useRef, useState } from "react";

import type { Library } from "../../data/library";
import type { Result } from "../../data/query/evaluate";
import { EMPTY_FILTER, filterToParams } from "../../data/query/filter";
import { type Part, sharesOf } from "../../data/query/shares";
import { counted } from "../../ui/Figures";
import { Flag } from "../../ui/Flag";
import { Fold } from "../../ui/Fold";
import { useGuestVisit } from "../../ui/guest/useGuest";
import { Link } from "../../ui/Link";
import { Segmented } from "../../ui/Segmented";
import { type Kind, KINDS, kindsOf, percent } from "./data";

const FIRST = 5;
type Shown = Exclude<Part, "kinds">;
const PARTS: { value: Shown; label: string; more: [one: string, several: string] }[] = [
  { value: "rarities", label: "Rarity", more: ["more rarity", "more rarities"] },
  { value: "conditions", label: "Condition", more: ["more condition", "more conditions"] },
  { value: "languages", label: "Language", more: ["more language", "more languages"] },
];

/** How the copies are spread. A line leads to its cards. */
export function WhatYouOwn({ library, stacks, file }: { library: Library; stacks: Result; file: string | undefined }) {
  const heading = useRef<HTMLHeadingElement>(null);
  const bar = useRef<HTMLDivElement>(null);
  useGuestVisit(bar, heading, file, stacks.totals.copies);
  const [part, setPart] = useState<Shown>("rarities");
  const shares = useMemo(() => sharesOf(library, stacks), [library, stacks]);
  const kinds = useMemo(() => kindsOf(library), [library]);
  const shown = shares[part];
  const most = shown[0]?.copies ?? 1;
  const all = shown.reduce((sum, { copies }) => sum + copies, 0);
  const lines = (some: typeof shown) => (
    <ul className="home-shares">
      {some.map(({ value, label, copies }) => (
        <li key={value}>
          <Link to={`/cards?${filterToParams({ ...EMPTY_FILTER, owned: "owned", [part]: [value] })}`}>
            <span>{part === "languages" && <Flag language={value} />}{part === "rarities" ? value : label}</span>
            <span className="home-share"><i style={{ width: `${(copies / most) * 100}%` }} /></span>
            <b>{copies.toLocaleString("en-US")}<span className="sr">{copies === 1 ? " copy, " : " copies, "}</span> <small>{percent(copies, all)}</small></b>
          </Link>
        </li>
      ))}
    </ul>
  );
  // A fold for a single line would take as much room as the line.
  const rest = shown.length > FIRST + 1 ? shown.slice(FIRST) : [];
  const { label, more } = PARTS.find(({ value }) => value === part)!;
  const present = (Object.keys(KINDS) as Kind[]).filter((kind) => kinds[kind] > 0);
  return (
    <section className="home-own" aria-labelledby="home-own">
      <h2 id="home-own" ref={heading}>What you own</h2>
      <div ref={bar} className="home-kinds" aria-hidden="true">{present.map((kind) => <i key={kind} className={`home-kind--${kind}`} style={{ flexGrow: kinds[kind] }} />)}</div>
      <ul className="home-legend" aria-label="Kinds of cards">
        {present.map((kind) => <li key={kind}><i className={`home-kind--${kind}`} aria-hidden="true" />{KINDS[kind]} <b>{kinds[kind].toLocaleString("en-US")}</b></li>)}
      </ul>
      <Segmented label="Spread by" value={part} options={PARTS} onChange={setPart} />
      <div role="group" aria-label={label}>
        {lines(rest.length > 0 ? shown.slice(0, FIRST) : shown)}
        {rest.length > 0 && (
          <Fold key={part} title={<span>{rest.length} {more[rest.length === 1 ? 0 : 1]} <small>{counted(rest.reduce((sum, { copies }) => sum + copies, 0), "copy")}</small></span>}>
            {lines(rest)}
          </Fold>
        )}
      </div>
    </section>
  );
}
