import { type ReactNode, useState } from "react";

import { cardPicture } from "../../data/addresses";
import type { Item } from "../../data/scan";
import { Dialog } from "../Dialog";
import { Icon } from "../Icon";
import { Zoom } from "./Zoom";

interface CardPicturesProps {
  item: Pick<Item, "card_url" | "frame_url" | "name" | "order">;
  /** The card it may be a repeat of. */
  before?: Pick<Item, "card_url" | "frame_url" | "order"> | null | undefined;
  /** Of the catalog: the answer that is pointed at, chosen, or the most likely one. */
  image: number | null;
  /** The place on the own card that decides, large. */
  children?: ReactNode;
}

/** The own card beside the one of the catalog, always at the top of the window: a look tells whether they are the same. */
export function CardPictures({ item, before, image, children }: CardPicturesProps) {
  const [large, setLarge] = useState(false);
  const own = item.card_url ?? item.frame_url;
  const earlier = before && (before.card_url ?? before.frame_url);
  const when = before && before.order > item.order ? "after" : "before";
  return (
    <div className="review-look">
      <figure>
        {own ? <button type="button" aria-label="Your card, large" aria-haspopup="dialog" onClick={() => setLarge(true)}><img src={own} alt="Your card, as it was scanned" /></button> : <span className="review-none"><Icon name="camera" /></span>}
        <figcaption>Your card</figcaption>
      </figure>
      {/* Whether it is the same card again is decided between these two, so they stand side by side. */}
      {before && <figure>{earlier ? <img src={earlier} alt={`The card that was scanned ${when}`} /> : <span className="review-none"><Icon name="cards" /></span>}<figcaption>Scanned {when}</figcaption></figure>}
      <figure>
        {image === null ? <span className="review-none"><Icon name="cards" /></span> : <img src={cardPicture(image)} alt="The card in the catalog" />}
        <figcaption>Catalog</figcaption>
      </figure>
      {children}
      {own && <Dialog open={large} onClose={() => setLarge(false)} title={item.name ?? "Your card"} wide><Zoom address={own} /></Dialog>}
    </div>
  );
}
