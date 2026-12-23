/** Addresses of pages and pictures, in one place. */

/** What tells the printings of a card apart. */
export interface PrintingName {
  code: string;
  rarity: string;
  /** Only where the artwork makes the difference. */
  image?: number | null;
}
/**
 * A card's page, opened at one of its printings. From a list of cards, `"card"` says that the printing is only the
 * one whose price stood there and nobody chose it; the page then assumes nothing about it.
 */
export function cardAddress(id: number, printing?: PrintingName, from: "printing" | "card" = "printing"): string {
  return printing ? `/cards/${id}?${printingParams(printing)}${from === "card" ? "&by=card" : ""}` : `/cards/${id}`;
}
export function printingParams({ code, rarity, image }: PrintingName): URLSearchParams {
  return new URLSearchParams({ code, rarity, ...(typeof image === "number" && { image: `${image}` }) });
}
/** The same as one text, for a choice, a key or anything else that is kept. Never keep a printing's position; see `Library`. */
export const printingId = (printing: PrintingName): string => `${printingParams(printing)}`;
/** A storage, opened where these copies are. `card`: the passcode, to find the card in a section or where nothing has a position. */
export function storageAddress(name: string, position?: string | null, card?: number): string {
  const place = new URLSearchParams({ ...(position && { at: position }), ...(card !== undefined && { card: `${card}` }) });
  return `/storage/${encodeURIComponent(name)}${place.size > 0 ? `?${place}` : ""}`;
}
export const setAddress = (id: string): string => `/sets/${encodeURIComponent(id)}`;

/** A card's picture; `large` is for one card on a page, not for lists. */
export const cardPicture = (image: number, size: "normal" | "large" = "normal"): string =>
  `/media/cards/${image}${size === "large" ? "?size=large" : ""}`;
/** The same picture of a card or a scan in the size for looking at, from its small address. */
export const largePicture = (address: string): string =>
  address.startsWith("/media/cards/") ? `${address.split("?")[0]}?size=large` : address.replace("size=small", "size=full");
/** The photo of a storage; `file` changes with it, so the browser never shows an old one. */
export const storagePhoto = (collection: string, storage: string, file: string): string =>
  `/api/v1/collections/${encodeURIComponent(collection)}/storage/${encodeURIComponent(storage)}/image?v=${encodeURIComponent(file)}`;
/** The own picture of a sealed product; `file` changes with it. */
export const productPhoto = (product: string, file: string): string => `/api/v1/sealed/products/${encodeURIComponent(product)}/image?v=${encodeURIComponent(file)}`;
/** `cover`: a code, or the id of a set that shares its code. */
export const setPicture = (cover: string): string => `/media/sets/${encodeURIComponent(cover)}`;
/** The picture somebody chose for one set. */
export const ownSetPicture = (file: string): string => `/media/own-sets/${encodeURIComponent(file)}`;
