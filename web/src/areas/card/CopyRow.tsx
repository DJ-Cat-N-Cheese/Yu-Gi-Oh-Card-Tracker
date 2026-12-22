import { useEffect, useEffectEvent } from "react";

import { cardPicture } from "../../data/addresses";
import { copyWords } from "../../data/copies";
import { entryOf, type Library, printingPrice, traitsOf } from "../../data/library";
import { useQuantity } from "../../data/quantity";
import { IconButton } from "../../ui/Button";
import { CopyMarks, type OwnScans, StoragePlace } from "../../ui/CopyMarks";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Price } from "../../ui/Price";
import { RarityStamp } from "../../ui/Rarity";
import { Row, Thumb } from "../../ui/Row";
import { Stepper, UndoPlace } from "../../ui/Stepper";
import { NOT_LISTED } from "./queries";

interface CopyRowProps {
  library: Library;
  stack: number;
  file: string;
  /** The collection no longer has it; it is only here for its change. */
  gone: boolean;
  /** While true, the row has to stay; see `useRowsInUse`. */
  onUse: (inUse: boolean) => void;
  scans: OwnScans | undefined;
  onOpen: () => void;
  onEdit: () => void;
}

/** Equal copies: what they are, where they are and how many. The number is saved a moment after the last press. */
export function CopyRow({ library, stack, file, gone, onUse, scans, onOpen, onEdit }: CopyRowProps) {
  const { printings, rarities, stacks, cards } = library;
  const printing = stacks.printing[stack]!;
  const code = stacks.code[stack]!;
  const traits = traitsOf(library, stack);
  const { quantity, set, undo, hold, locked, refused, isSaving, isOpen, change } = useQuantity(file, entryOf(library, stack), code);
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
        detail={<span className="card-copy-lines"><CopyMarks traits={traits} scans={scans} /><StoragePlace traits={traits} link />{printing >= printings.listed && <span>{NOT_LISTED}</span>}</span>}
        tip={words}
        before={<Thumb picture={image === undefined ? undefined : cardPicture(image)} />}
        onOpen={onOpen}
        actions={
          <span className="card-copy-end">
            <UndoPlace undo={undo} onHold={hold}><Price price={printingPrice(library, printing)} /></UndoPlace>
            <Stepper label={`Copies of ${words}`} value={gone && !isSaving ? 0 : quantity} disabled={locked || (gone && !isSaving)} refused={refused} onChange={set} />
            <IconButton icon="edit" label={`Edit ${words}`} look="quiet" onClick={onEdit} disabled={locked || gone} />
          </span>
        }
      />
      {change.problem && <li className="card-copy-problem"><NotSavedNote change={change} /></li>}
    </>
  );
}
