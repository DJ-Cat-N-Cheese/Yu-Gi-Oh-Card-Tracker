import type { ReactNode } from "react";

import { cardAddress, cardPicture } from "../../data/addresses";
import { useLibrary } from "../../data/catalog";
import { isLimited, type Vocabulary } from "../../data/library";
import { rarityOf } from "../../data/scan";
import { BeforeAfter } from "../../ui/BeforeAfter";
import { ConditionMark, EditionMark, LanguageMark, StoragePlace } from "../../ui/CopyMarks";
import { counted } from "../../ui/Figures";
import { LargePicture } from "../../ui/LargePicture";
import { RarityStamp } from "../../ui/Rarity";
import { List, Row, Thumb } from "../../ui/Row";
import { type Change, CHANGES, type EventLine, signed } from "./words";

type Library = ReturnType<typeof useLibrary>["library"];
type Copy = NonNullable<EventLine["before"]>;

const NO_COLLECTION: readonly string[] = [];
const NAMES: Record<Change, string> = { added: "Added", removed: "Removed", moved: "Moved", changed: "Changed" };

/** What happened to the copies of an event: what was added and what was removed apart, each with its sum. */
export function CopyLines({ lines, sums }: { lines: readonly EventLine[]; sums: Record<Change, number> }) {
  const { library } = useLibrary(NO_COLLECTION); // for the short forms; until it is there the names stand alone
  return (
    <LargePicture>
      {CHANGES.filter((change) => sums[change] > 0).map((change) => {
        const own = lines.filter(({ kind }) => kind === change);
        const left = sums[change] - own.reduce((total, { copies }) => total + copies, 0);
        return (
          <section key={change} className={`history-group history-group--${change}`} aria-labelledby={`history-${change}`}>
            <h3 id={`history-${change}`}>{NAMES[change]} <span>{signed(change, sums[change])} {sums[change] === 1 ? "card" : "cards"}</span></h3>
            <List label={NAMES[change]}>{own.map((line, at) => <Line key={at} line={line} library={library} />)}</List>
            {left > 0 && <p className="small">{counted(left, "card")} more: see the full log.</p>}
          </section>
        );
      })}
    </LargePicture>
  );
}

const samePrinting = (one: Copy, other: Copy) => one.set_code === other.set_code && one.rarity === other.rarity && one.image_id === other.image_id;
const sameTraits = (one: Copy, other: Copy) => one.condition === other.condition && one.language === other.language && one.first_edition === other.first_edition;
const samePlace = (one: Copy, other: Copy) => one.storage === other.storage && one.position === other.position;

function Line({ line, library }: { line: EventLine; library: Library }) {
  const { kind, copies, card_id: card, image_id: image, name, before } = line;
  const reprinted = before && !samePrinting(before, line);
  const altered = before && !sameTraits(before, line);
  const elsewhere = before && !samePlace(before, line);
  const known = line.set_code || line.rarity || line.language || line.condition || line.first_edition;
  return (
    <Row
      {...(card && { to: cardAddress(card) })}
      before={<><b className="history-number">{signed(kind, copies)}{(kind === "moved" || kind === "changed") && "×"}</b><Thumb picture={card ? cardPicture(image ?? card) : undefined} /></>}
      title={name}
      detail={(known || line.storage || elsewhere) && (
        <span className="history-copy">
          {(reprinted || altered) && !(reprinted && altered) && <Marks copy={line} library={library} printing={!reprinted} traits={!altered} />}
          {!reprinted && !altered && known && <Marks copy={line} library={library} />}
          {reprinted && <BeforeAfter before={<Marks copy={before} library={library} traits={false} />} after={<Marks copy={line} library={library} traits={false} />} />}
          {altered && <BeforeAfter before={<Marks copy={before} library={library} printing={false} />} after={<Marks copy={line} library={library} printing={false} />} />}
          {elsewhere ? <BeforeAfter before={<Place copy={before} />} after={<Place copy={line} />} /> : line.storage && <Place copy={line} />}
        </span>
      )}
    />
  );
}

const Place = ({ copy }: { copy: Copy }): ReactNode => <StoragePlace traits={{ storage: copy.storage ?? null, position: copy.position ?? null }} />;

const languageOf = (vocabulary: Vocabulary | undefined, id: string) => vocabulary?.languages.find((one) => one.id === id) ?? { id, label: id };
const conditionOf = (vocabulary: Vocabulary | undefined, id: string) => vocabulary?.conditions.find((one) => one.id === id) ?? { id, label: id, short: id };

/** Flag, set code, rarity, condition and edition, as far as they are known. */
function Marks({ copy, library, printing = true, traits = true }: { copy: Copy; library: Library; printing?: boolean; traits?: boolean }) {
  const { set_code: code, language, condition, first_edition: firstEdition } = copy;
  const rarity = printing && rarityOf(library, copy.rarity ?? null);
  const limited = Boolean(library && code && isLimited(library.vocabulary, code));
  return (
    <span className="marks">
      {traits && language && <LanguageMark language={languageOf(library?.vocabulary, language)} />}
      {printing && code && <span>{code}</span>}
      {rarity && <RarityStamp rarity={rarity} />}
      {traits && condition && <ConditionMark condition={conditionOf(library?.vocabulary, condition)} />}
      {traits && <EditionMark traits={{ firstEdition: firstEdition ?? false, limited }} />}
    </span>
  );
}
