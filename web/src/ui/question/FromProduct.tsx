import { Button } from "../Button";
import { useKeys } from "../useKeys";
import { WhereFrom } from "../WhereFrom";
import type { Details, Question } from "./answer";
import { CardPictures } from "./CardPictures";
import { type Given } from "./data";
import { type InWindow, OwnPicture } from "./OneQuestion";

interface FromProductProps {
  details: Details;
  onDone: (ids: string[], given?: Given, step?: string | null) => void;
  onNext?: (() => void) | undefined;
  onDiscard: (items: readonly Question[]) => void;
  discarding: boolean;
  inWindow?: InWindow | undefined;
}

/** What the card is, is clear; only from which opened product it came is not. */
export function FromProduct({ details, onDone, onNext, onDiscard, discarding, inWindow }: FromProductProps) {
  useKeys({ Delete: discarding ? undefined : () => onDiscard([details]) }, inWindow !== undefined);
  const Heading = inWindow ? "h3" : "h2";
  return (
    <>
      {inWindow && <CardPictures item={details} image={details.image_id} />}
      <div>
        <Heading className="review-asks" tabIndex={-1}>{details.asks.text}</Heading>
        <p className="small">{[details.name, details.set_code, details.rarity].filter(Boolean).join(", ")}.{details.product_note && ` ${details.product_note}`}</p>
      </div>
      <div className="review-compare">
        {!inWindow && <OwnPicture details={details} />}
        <div className="review-words"><WhereFrom key={details.id} asked inWindow={inWindow !== undefined} cards={[{ ...details, state: "needs_review" }]} onDone={(ids, step) => onDone(ids, undefined, step)} /></div>
      </div>
      <div className={inWindow ? "actions review-leave" : "review-actions"}>
        {inWindow?.link}
        <Button disabled={!onNext} onClick={onNext}>Next card{!inWindow && <> <kbd>↓</kbd></>}</Button>
        <Button look="danger" busy={discarding} onClick={() => onDiscard([details])}>Discard <kbd>Del</kbd></Button>
      </div>
    </>
  );
}
