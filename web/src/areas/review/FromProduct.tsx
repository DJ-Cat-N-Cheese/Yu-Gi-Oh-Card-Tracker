import { Button } from "../../ui/Button";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { useKeys } from "../../ui/useKeys";
import { WhereFrom } from "../../ui/WhereFrom";
import type { Details, Question } from "./answer";
import { type Given, useSkip } from "./data";
import { OwnPicture } from "./OneQuestion";

/** What the card is, is clear; only from which opened product it came is not. */
export function FromProduct({ details, onDone, onDiscard, discarding }: { details: Details; onDone: (ids: string[], given?: Given) => void; onDiscard: (items: readonly Question[]) => void; discarding: boolean }) {
  const skip = useSkip(onDone);
  const skipped = details.status === "skipped";
  useKeys({ s: skipped ? undefined : () => skip.run(details), Delete: discarding ? undefined : () => onDiscard([details]) });
  return (
    <>
      <div>
        <h2 className="review-asks">{details.asks.text}</h2>
        <p className="small">{[details.name, details.set_code, details.rarity].filter(Boolean).join(", ")}.{details.product_note && ` ${details.product_note}`}</p>
      </div>
      <div className="review-compare">
        <OwnPicture details={details} />
        <div className="review-words"><WhereFrom key={details.id} asked cards={[{ ...details, state: "needs_review" }]} onDone={onDone} /></div>
      </div>
      <NotSavedNote change={skip} />
      <div className="review-actions">
        {!skipped && <Button busy={skip.busy} onClick={() => skip.run(details)}>Skip <kbd>S</kbd></Button>}
        <Button look="danger" busy={discarding} onClick={() => onDiscard([details])}>Discard <kbd>Del</kbd></Button>
      </div>
    </>
  );
}
