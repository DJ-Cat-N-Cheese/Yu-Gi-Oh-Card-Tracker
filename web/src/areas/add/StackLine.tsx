import { useEffect, useEffectEvent, useRef } from "react";

import { cardAddress } from "../../data/addresses";
import { copyWords } from "../../data/copies";
import { type CopyTraits, entryOf, type Library, printingName, type Rarity, traitsOf } from "../../data/library";
import type { PictureOverview } from "../../data/query/pictures";
import { useQuantity } from "../../data/quantity";
import { rowPicture } from "../../data/rowPicture";
import { CopyMarks, StoragePlace } from "../../ui/CopyMarks";
import { useDrag } from "../../ui/dnd/Places";
import { useStay } from "../../ui/keptPlaces";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { RarityStamp } from "../../ui/Rarity";
import { Row, Thumb } from "../../ui/Row";
import { Stepper, UndoPlace } from "../../ui/Stepper";
import { noteOut, type Touched } from "./added";
import type { Lines } from "./lines";
import { printingOfKind, traitsOfKind } from "./stacks";

interface StackLineProps {
  library: Library;
  overview: PictureOverview | undefined;
  file: string;
  stack: number;
  /** The key of the stack. */
  line: string;
  /** Where the line says how one copy is taken out of it. */
  lines: Lines;
  /** The mouse can drag it away. */
  lifts?: boolean;
  /** Not the number of copies, but how many more or fewer there are than `before`. `coming`: so many are on their way; until they are there the number cannot be changed. */
  since?: { before: number; kind: "added" | "removed"; coming: number };
}

interface Lift {
  ref?: (element: HTMLElement | null) => void;
  onMouseDown?: (event: { nativeEvent: MouseEvent }) => void;
  "data-lift"?: string;
}

/** Equal copies with their number, which can be changed at once. It needs a key that belongs to the stack. */
export function StackLine({ library, overview, file, stack, line, lines, lifts = false, since }: StackLineProps) {
  const { stacks, printings, cards, rarities } = library;
  const printing = stacks.printing[stack]!;
  const card = printings.card[printing]!;
  const traits = traitsOf(library, stack);
  const name = cards.name[card]!;
  const code = stacks.code[stack]!;
  const { quantity, set, undo, hold, locked: isLocked, refused, isOpen, change } = useQuantity(file, entryOf(library, stack), name, (step) => noteOut(file, line, step));
  const locked = isLocked || (since?.coming ?? 0) !== 0;
  useStay(line, isOpen);
  const words = `${name}, ${code}, ${copyWords(traits)}`;
  const before = since?.before ?? 0;
  // A line stays in its part until it says 0.
  const count = since?.kind === "removed" ? Math.min(0, quantity + since.coming - before) : Math.max(0, quantity - before);
  const takeOne = useEffectEvent(() => {
    if (quantity > (since?.kind === "added" ? before : 0) && !locked) set(quantity - 1);
  });
  useEffect(() => lines.add(line, () => takeOne()), [lines, line]);

  // The row is drawn by `Row`, so what lifts it is put onto its element.
  const mark = useRef<HTMLSpanElement>(null);
  const { ref: lift, onMouseDown, "data-lift": lifted } = useDrag(lifts ? `line:${line}` : undefined) as Lift;
  const press = useEffectEvent((event: MouseEvent) => {
    if (!(event.target instanceof Element && event.target.closest(".add-line-end"))) onMouseDown?.({ nativeEvent: event });
  });
  useEffect(() => {
    const row = mark.current?.closest("li");
    if (!lift || !row) return;
    const down = (event: MouseEvent) => press(event);
    const still = (event: Event) => event.preventDefault(); // the browser would drag the link
    lift(row);
    row.addEventListener("mousedown", down);
    row.addEventListener("dragstart", still);
    return () => {
      lift(null);
      row.removeEventListener("mousedown", down);
      row.removeEventListener("dragstart", still);
    };
  }, [lift]);
  return (
    <>
      <Row
        title={name}
        to={cardAddress(cards.id[card]!, printingName(library, printing))}
        tip={words}
        before={<Thumb picture={rowPicture(library, overview, card, printing, [stack], { asCard: false, ownScans: false }).address} />}
        detail={<span ref={mark} className="add-line" data-line={line} data-lift={lifted}><Facts code={code} rarity={rarities[printings.rarity[printing]!]!} traits={traits} /></span>}
        actions={
          <span className="add-line-end">
            <UndoPlace undo={undo} onHold={hold}>{null}</UndoPlace>
            {since
              ? <Stepper label={`${since.kind === "added" ? "Added" : "Removed"} of ${words}`} value={count} isChange {...(since.kind === "removed" && { min: -before, max: 0 })} disabled={locked} refused={refused} onChange={(next) => set(before + next)} />
              : <Stepper label={`Copies of ${words}`} value={count} disabled={locked} refused={refused} onChange={set} />}
          </span>
        }
      />
      {change.problem && <li className="add-problem"><NotSavedNote change={change} /></li>}
    </>
  );
}

/** The same words in every list of this page: language, code, rarity, condition, edition, and where the copy is. */
export const Facts = ({ code, rarity, traits }: { code: string; rarity: Rarity; traits: CopyTraits }) => (
  <><span>{code} <RarityStamp rarity={rarity} /></span><CopyMarks traits={traits} always />{traits.storage && <StoragePlace traits={traits} />}</>
);

/** The last copy was taken out. It can be put back. */
export function GoneLine({ library, overview, was: { kind }, out, onBack }: { library: Library; overview: PictureOverview | undefined; was: Touched; out: number; onBack: (out: number) => void }) {
  const card = library.cards.id.indexOf(kind.card_id);
  if (card < 0) return <></>;
  const name = library.cards.name[card]!;
  const traits = traitsOfKind(library, kind);
  const printing = printingOfKind(library, kind) ?? -1;
  const { address } = rowPicture(library, overview, card, printing, [], { asCard: printing < 0, ownScans: false });
  const words = `${name}, ${kind.set_code}, ${copyWords(traits)}`;
  return (
    <Row
      title={name}
      to={cardAddress(kind.card_id, printing < 0 ? undefined : printingName(library, printing))}
      tip={words}
      before={<Thumb picture={address} />}
      detail={<span className="add-line"><Facts code={kind.set_code} rarity={library.rarities.find(({ label }) => label === kind.rarity) ?? { label: kind.rarity, short: kind.rarity, known: false }} traits={traits} /></span>}
      actions={<span className="add-line-end"><Stepper label={`Removed of ${words}`} value={out} min={out} max={0} isChange onChange={onBack} /></span>}
    />
  );
}
