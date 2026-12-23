import { type ReactNode, useState } from "react";

import { cardPicture } from "../../data/addresses";
import type { Item } from "../../data/scan";
import { Icon } from "../Icon";
import { PictureButton, PictureWindow } from "../PictureWindow";
import { picturesOf, type Scanned } from "./pictures";

interface CardPicturesProps {
  item: Scanned & Pick<Item, "name">;
  /** The card it may be a repeat of. */
  before?: Scanned | null | undefined;
  /** Of the catalog: the answer that is pointed at, chosen, or the most likely one. */
  image: number | null;
  /** The place on the own card that decides, large. */
  children?: ReactNode;
}

/** The own card beside the one of the catalog, always at the top of the window: a look tells whether they are the same. A press shows them large. */
export function CardPictures({ item, before, image, children }: CardPicturesProps) {
  const [large, setLarge] = useState<number>();
  const pictures = picturesOf(item, before, image);
  const own = item.card_url ?? item.frame_url;
  const earlier = before && (before.card_url ?? before.frame_url);
  const show = (name: string) => () => setLarge(pictures.findIndex((one) => one.name === name));
  return (
    <div className="review-look">
      <figure>
        {own ? <PictureButton name="Your card" onOpen={show("Your card")}><img src={own} alt="Your card, as it was scanned" /></PictureButton> : <span className="review-none"><Icon name="camera" /></span>}
        <figcaption>Your card</figcaption>
      </figure>
      {/* Whether it is the same card again is decided between these two, so they stand side by side. */}
      {before && <figure>{earlier ? <PictureButton name="Scanned before" onOpen={show("Scanned before")}><img src={earlier} alt="The card that was scanned before" /></PictureButton> : <span className="review-none"><Icon name="cards" /></span>}<figcaption>Scanned before</figcaption></figure>}
      <figure>
        {image === null ? <span className="review-none"><Icon name="cards" /></span> : <PictureButton name="Catalog picture" onOpen={show("Catalog")}><img src={cardPicture(image)} alt="The card in the catalog" /></PictureButton>}
        <figcaption>Catalog</figcaption>
      </figure>
      {children}
      <PictureWindow title={item.name ?? "Your card"} pictures={pictures} at={large} onClose={() => setLarge(undefined)} />
    </div>
  );
}
