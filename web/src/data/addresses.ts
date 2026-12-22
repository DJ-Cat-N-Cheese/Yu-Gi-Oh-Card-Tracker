/** Addresses of pages and pictures, in one place. */

/** What tells the printings of a card apart. */
export interface PrintingName {
  code: string;
  rarity: string;
  /** Only where the artwork makes the difference. */
  image?: number | null;
}
/** A card's page, opened at one of its printings. */
export function cardAddress(id: number, printing?: PrintingName): string {
  return printing ? `/cards/${id}?${printingParams(printing)}` : `/cards/${id}`;
}
export function printingParams({ code, rarity, image }: PrintingName): URLSearchParams {
  return new URLSearchParams({ code, rarity, ...(typeof image === "number" && { image: `${image}` }) });
}
export const setAddress = (id: string): string => `/sets/${encodeURIComponent(id)}`;

/** A card's picture; `large` is for one card on a page, not for lists. */
export const cardPicture = (image: number, size: "normal" | "large" = "normal"): string =>
  `/media/cards/${image}${size === "large" ? "?size=large" : ""}`;
export const setPicture = (code: string): string => `/media/sets/${encodeURIComponent(code)}`;
