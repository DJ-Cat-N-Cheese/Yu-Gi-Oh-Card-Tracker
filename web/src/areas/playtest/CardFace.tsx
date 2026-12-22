import type { CSSProperties } from "react";

import { cardPicture } from "../../data/addresses";
import { type Card, nameOf } from "./duel";

/** The back of a card: the picture the owner may have, over one of our own. */
export const BACK = { "--card-back": "url(/media/card-back)" } as CSSProperties;

export function CardBack() {
  return <span className="playtest-face playtest-face--back" />;
}

/** The front, with the name under it for as long as there is no picture. `peek`: also of a face-down card, if this view may. */
export function CardFace({ card, peek = false, large = false }: { card: Card; peek?: boolean; large?: boolean }) {
  if (card.name === null || (card.face_down && !peek)) return <CardBack />;
  return (
    <span className="playtest-face">
      <span aria-hidden="true">{nameOf(card)}</span>
      {card.card_id !== null && (
        <img key={card.card_id} src={cardPicture(card.card_id, large ? "large" : "normal")} alt="" decoding="async" draggable={false} onError={(event) => { event.currentTarget.hidden = true; }} />
      )}
    </span>
  );
}
