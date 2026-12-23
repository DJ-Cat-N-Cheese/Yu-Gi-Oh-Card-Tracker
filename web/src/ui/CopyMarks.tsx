import "./CopyMarks.css";

import { BEST_KNOWN, type CopySummary, editionOf } from "../data/copies";
import type { CopyTraits, Vocabulary } from "../data/library";
import { storageAddress } from "../data/addresses";
import { positionWords } from "../data/positions";
import { Flag } from "./Flag";
import { Icon } from "./Icon";
import { Link } from "./Link";

/*
 * The only place that decides how language, condition, edition and storage of a copy look. Every mark has its word:
 * read out always, and as a bubble under the mouse, on keyboard focus and while a finger is held on it.
 */

const look = (kind: string): string => `mark mark--${kind.toLowerCase().replaceAll(" ", "-")}`;

export function LanguageMark({ language: { id, label } }: { language: CopyTraits["language"] }) {
  return <span data-tip={label}><Flag language={id} /><span className="sr">{label}</span></span>;
}

export function ConditionMark({ condition: { id, label, short } }: { condition: CopyTraits["condition"] }) {
  return <span data-tip={label}><span className={look(id)} aria-hidden="true">{short}</span><span className="sr">{label}</span></span>;
}

export function EditionMark({ traits }: { traits: Pick<CopyTraits, "firstEdition" | "limited"> }) {
  const edition = editionOf(traits);
  return edition && <span data-tip={edition.name}><span className={look("edition")} aria-hidden="true">{edition.sign}</span><span className="sr">{edition.name}</span></span>;
}

/** Language, condition and edition of equal copies, for a row. Near mint is only said with `always`: the owner's choice. */
export function CopyMarks({ traits, always = false, scans }: { traits: CopyTraits; always?: boolean; scans?: OwnScans | undefined }) {
  return (
    <span className="marks">
      <LanguageMark language={traits.language} />
      {(always || traits.condition.id !== BEST_KNOWN) && <ConditionMark condition={traits.condition} />}
      <EditionMark traits={traits} />
      {scans && <ScansMark scans={scans} />}
    </span>
  );
}

/** Where copies are kept. `link`: the name leads there. */
export function StoragePlace({ traits: { storage, position }, link = false }: { traits: Pick<CopyTraits, "storage" | "position">; link?: boolean }) {
  return (
    <span className="place-of">
      <Icon name="storage" />
      <span className="sr">Storage: </span>
      <span>{!storage ? "No storage" : link ? <Link to={storageAddress(storage, position)}><b>{storage}</b></Link> : <b>{storage}</b>}{position && <> {positionWords(position)}</>}</span>
    </span>
  );
}

export interface OwnScans {
  count: number;
  /** One of them is hard to make out. */
  poor?: boolean;
}

/** How many scans the owner has of these copies. The pictures themselves are on the card's page. */
export function ScansMark({ scans: { count, poor = false } }: { scans: OwnScans }) {
  if (count === 0) return null;
  const words = `${count === 1 ? "1 scan" : `${count} scans`} of your own copies${poor ? ", at least one is hard to read" : ""}`;
  return (
    <span className={poor ? "scans scans--poor" : "scans"} data-tip={words}>
      <Icon name="camera" />
      <span aria-hidden="true">{count}</span>
      {poor && <Icon name="warning" />}
      <span className="sr">{words}</span>
    </span>
  );
}

const MOST_FLAGS = 2;
const MOST_MARKS = 2;

/** So many flags as have room, or one less and how many more there are. */
function FlagsIn({ languages, room, className }: { languages: CopySummary["languages"]; room: number; className?: string }) {
  const shown = languages.length > room ? room - 1 : room;
  return (
    <span className={className} aria-hidden="true">
      {languages.slice(0, shown).map(({ id }) => <Flag key={id} language={id} />)}
      {languages.length > shown && <span>+{languages.length - shown}</span>}
    </span>
  );
}

/** The same beside the price of a tile: as many as fit there. The style sheet knows how wide the tile is. */
export function FlagsBesidePrice({ languages }: { languages: CopySummary["languages"] }) {
  if (languages.length === 0) return null;
  return (
    <span className="marks">
      <FlagsIn languages={languages} room={4} className="flags-wide" />
      <FlagsIn languages={languages} room={2} className="flags-narrow" />
      <span className="sr">{languages.map(({ label }) => label).join(", ")}</span>
    </span>
  );
}

/** The languages of the copies behind a tile: two flags, then a number. The words are in the tile's own bubble. */
export function LanguageFlags({ languages }: { languages: CopySummary["languages"] }) {
  const more = languages.length - MOST_FLAGS;
  return (
    <span className="marks">
      {languages.slice(0, MOST_FLAGS).map(({ id }) => <Flag key={id} language={id} />)}
      {more > 0 && <span aria-hidden="true">+{more}</span>}
      <span className="sr">{languages.map(({ label }) => label).join(", ")}</span>
    </span>
  );
}

/** On the picture: what is unusual about the copies. A number behind it if only some of them are. */
export function SharedMarks({ marks }: { marks: CopySummary["marks"] }) {
  if (marks.length === 0) return null;
  const more = marks.length - MOST_MARKS;
  return (
    <span className="marks">
      {marks.slice(0, MOST_MARKS).map(({ kind, sign, copies, all, name }) => (
        <span key={name} className={look(kind)} aria-hidden="true">{sign}{!all && <i>{copies}</i>}</span>
      ))}
      {more > 0 && <span className={look("edition")} aria-hidden="true">+{more}</span>}
      <span className="sr">{marks.map(({ copies, all, name }) => (all ? name : `${copies} of them ${name}`)).join(", ")}</span>
    </span>
  );
}

/** What the marks mean: every language, every condition, both editions. */
export function MarkLegend({ vocabulary: { languages, conditions } }: { vocabulary: Vocabulary }) {
  return (
    <>
      <h3>Languages</h3>
      <ul className="legend">{languages.map(({ id, label }) => <li key={id}><Flag language={id} /> {label}</li>)}</ul>
      <h3>Conditions</h3>
      <ul className="legend">{conditions.map(({ id, label, short }) => <li key={id}><span className={look(id)}>{short}</span> {label}</li>)}</ul>
      <p className="small">A card without a condition mark is Near Mint. GD with a 1 behind it: one of several copies is Good.</p>
      <h3>Edition</h3>
      <ul className="legend">
        <li><span className={look("edition")}>1st</span> 1st edition</li>
        <li><span className={look("edition")}>LE</span> Limited Edition</li>
      </ul>
      <p className="small">A card without an edition mark is unlimited.</p>
    </>
  );
}
