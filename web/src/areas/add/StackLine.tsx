import { useEffect, useEffectEvent, useRef } from "react";

import { cardAddress } from "../../data/addresses";
import { copyWords } from "../../data/copies";
import { entryOf, type Library, printingName, traitsOf } from "../../data/library";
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
import type { Lines } from "./lines";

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
  /** So many of the copies are not counted here, because they were there before. */
  before?: number;
}

interface Lift {
  ref?: (element: HTMLElement | null) => void;
  onMouseDown?: (event: { nativeEvent: MouseEvent }) => void;
  "data-lift"?: string;
}

/** Equal copies with their number, which can be changed at once. It needs a key that belongs to the stack. */
export function StackLine({ library, overview, file, stack, line, lines, lifts = false, before = 0 }: StackLineProps) {
  const { stacks, printings, cards, rarities } = library;
  const printing = stacks.printing[stack]!;
  const card = printings.card[printing]!;
  const traits = traitsOf(library, stack);
  const name = cards.name[card]!;
  const code = stacks.code[stack]!;
  const { quantity, set, undo, hold, locked, refused, isOpen, change } = useQuantity(file, entryOf(library, stack), name);
  useStay(line, isOpen);
  const words = `${name}, ${code}, ${copyWords(traits)}`;
  const count = Math.max(0, quantity - before);
  const takeOne = useEffectEvent(() => {
    if (count > 0 && !locked) set(before + count - 1);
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
        detail={<span ref={mark} className="add-line" data-line={line} data-lift={lifted}><span>{code} <RarityStamp rarity={rarities[printings.rarity[printing]!]!} /></span><CopyMarks traits={traits} />{traits.storage && <StoragePlace traits={traits} />}</span>}
        actions={
          <span className="add-line-end">
            <UndoPlace undo={undo} onHold={hold}>{null}</UndoPlace>
            <Stepper label={`Copies of ${words}`} value={count} disabled={locked} refused={refused} onChange={(next) => set(before + next)} />
          </span>
        }
      />
      {change.problem && <li className="add-problem"><NotSavedNote change={change} /></li>}
    </>
  );
}
