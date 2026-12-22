import { cardAddress } from "../../data/addresses";
import { copyWords } from "../../data/copies";
import { entryOf, type Library, printingName, traitsOf } from "../../data/library";
import type { PictureOverview } from "../../data/query/pictures";
import { useQuantity } from "../../data/quantity";
import { rowPicture } from "../../data/rowPicture";
import { CopyMarks, StoragePlace } from "../../ui/CopyMarks";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { RarityStamp } from "../../ui/Rarity";
import { Row, Thumb } from "../../ui/Row";
import { Stepper, UndoPlace } from "../../ui/Stepper";

interface StackLineProps {
  library: Library;
  overview: PictureOverview | undefined;
  file: string;
  stack: number;
  /** So many of the copies are not counted here, because they were there before. */
  before?: number;
}

/** Equal copies with their number, which can be changed at once. It needs a key that belongs to the stack. */
export function StackLine({ library, overview, file, stack, before = 0 }: StackLineProps) {
  const { stacks, printings, cards, rarities } = library;
  const printing = stacks.printing[stack]!;
  const card = printings.card[printing]!;
  const traits = traitsOf(library, stack);
  const name = cards.name[card]!;
  const code = stacks.code[stack]!;
  const { quantity, set, undo, hold, locked, refused, change } = useQuantity(file, entryOf(library, stack), name);
  const words = `${name}, ${code}, ${copyWords(traits)}`;
  return (
    <>
      <Row
        title={name}
        to={cardAddress(cards.id[card]!, printingName(library, printing))}
        tip={words}
        before={<Thumb picture={rowPicture(library, overview, card, printing, [stack], { asCard: false, ownScans: false }).address} />}
        detail={<span className="add-line"><span>{code} <RarityStamp rarity={rarities[printings.rarity[printing]!]!} /></span><CopyMarks traits={traits} />{traits.storage && <StoragePlace traits={traits} />}</span>}
        actions={
          <span className="add-line-end">
            <UndoPlace undo={undo} onHold={hold}>{null}</UndoPlace>
            <Stepper label={`Copies of ${words}`} value={Math.max(0, quantity - before)} disabled={locked} refused={refused} onChange={(next) => set(before + next)} />
          </span>
        }
      />
      {change.problem && <li className="add-problem"><NotSavedNote change={change} /></li>}
    </>
  );
}
