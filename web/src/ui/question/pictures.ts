import { cardPicture } from "../../data/addresses";
import type { Item } from "../../data/scan";
import type { LargeImage } from "../PictureWindow";

export type Scanned = Pick<Item, "card_url" | "frame_url" | "order">;

/** The other card it may be a repeat of can also have been laid down later. */
const when = (item: Scanned, other: Scanned) => (other.order > item.order ? "after" : "before");
export const otherName = (item: Scanned, other: Scanned): string => `Scanned ${when(item, other)}`;
export const otherAlt = (item: Scanned, other: Scanned): string => `The card that was scanned ${when(item, other)}`;

/** The straightened card if there is one, otherwise the whole camera picture. */
function scanned(item: Scanned, name: string, alt: string): LargeImage[] {
  const address = item.card_url ?? item.frame_url;
  return address ? [{ name, alt, address, otherShape: !item.card_url }] : [];
}

/** What is compared about a scanned card, large: the own card first, the one of the catalog last. */
export const picturesOf = (item: Scanned, before: Scanned | null | undefined, image: number | null): LargeImage[] => [
  ...scanned(item, "Your card", "Your card, as it was scanned"),
  ...(before ? scanned(before, otherName(item, before), otherAlt(item, before)) : []),
  ...(image === null ? [] : [{ name: "Catalog", alt: "The card in the catalog", address: cardPicture(image, "large"), small: cardPicture(image) }]),
];
