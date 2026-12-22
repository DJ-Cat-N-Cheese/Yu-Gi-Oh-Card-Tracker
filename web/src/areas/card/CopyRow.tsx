import { useEffect, useEffectEvent } from "react";

import { cardPicture } from "../../data/addresses";
import { copyWords } from "../../data/copies";
import { entryOf, type Library, printingPrice, traitsOf } from "../../data/library";
import { useQuantity } from "../../data/quantity";
import { CopyMarks, StoragePlace } from "../../ui/CopyMarks";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Price } from "../../ui/Price";
import { RarityStamp } from "../../ui/Rarity";
import { Row, Thumb } from "../../ui/Row";
import { Stepper, UndoPlace } from "../../ui/Stepper";

interface CopyRowProps {
  library: Library;
  stack: number;
  file: string;
  /** The collection no longer has it; it is only here for its change. */
  gone: boolean;
  /** While true, the row has to stay; see `useRowsInUse`. */
  onUse: (inUse: boolean) => void;
  onOpen: () => void;
}

/** Equal copies: what they are, where they are and how many. The number is saved a moment after the last press. */
export function CopyRow({ library, stack, file, gone, onUse, onOpen }: CopyRowProps) {
  const { printings, rarities, stacks, cards } = library;
  const printing = stacks.printing[stack]!;
  const code = stacks.code[stack]!;
  const traits = traitsOf(library, stack);
  const { quantity, set, undo, hold, locked, refused, isOpen, change } = useQuantity(file, entryOf(library, stack), code);
  const use = useEffectEvent(onUse);
  useEffect(() => {
    if (!isOpen) return;
    use(true);
    return () => use(false);
  }, [isOpen]);
  const image = printings.image[printing] ?? cards.images[printings.card[printing]!]![0];
  const words = `${code}, ${copyWords(traits)}`;
  return (
    <>
      <Row
        title={<>{code} <RarityStamp rarity={rarities[printings.rarity[printing]!]!} /></>}
        detail={<span className="card-copy-lines"><CopyMarks traits={traits} /><StoragePlace traits={traits} /></span>}
        tip={words}
        before={<Thumb picture={image === undefined ? undefined : cardPicture(image)} />}
        onOpen={onOpen}
        actions={
          <span className="card-copy-end">
            <UndoPlace undo={undo} onHold={hold}><Price price={printingPrice(library, printing)} /></UndoPlace>
            <Stepper label={`Copies of ${words}`} value={gone && !locked ? 0 : quantity} disabled={locked || gone} refused={refused} onChange={set} />
          </span>
        }
      />
      {change.problem && <li className="card-copy-problem"><NotSavedNote change={change} /></li>}
    </>
  );
}
