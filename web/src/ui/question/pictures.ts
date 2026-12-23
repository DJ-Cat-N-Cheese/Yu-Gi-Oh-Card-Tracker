import { cardPicture } from "../../data/addresses";
import type { Item } from "../../data/scan";
import type { LargeImage } from "../PictureWindow";

export type Scanned = Pick<Item, "card_url" | "frame_url">;

/** The straightened card if there is one, otherwise the whole camera picture. */
function scanned(item: Scanned | null | undefined, name: string, alt: string): LargeImage[] {
  const address = item?.card_url ?? item?.frame_url;
  return address ? [{ name, alt, address, otherShape: !item?.card_url }] : [];
}

/** What is compared about a scanned card, large: the own card first, the one of the catalog last. */
export const picturesOf = (item: Scanned, before: Scanned | null | undefined, image: number | null): LargeImage[] => [
  ...scanned(item, "Your card", "Your card, as it was scanned"),
  ...scanned(before, "Scanned before", "The card that was scanned before"),
  ...(image === null ? [] : [{ name: "Catalog", alt: "The card in the catalog", address: cardPicture(image, "large"), small: cardPicture(image) }]),
];
