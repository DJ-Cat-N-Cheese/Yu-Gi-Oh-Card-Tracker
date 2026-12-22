/** Addresses of pages and pictures, in one place. */

export const cardAddress = (id: number): string => `/cards/${id}`;
export const setAddress = (id: string): string => `/sets/${encodeURIComponent(id)}`;

/** A card's picture; `large` is for one card on a page, not for lists. */
export const cardPicture = (image: number, size: "normal" | "large" = "normal"): string =>
  `/media/cards/${image}${size === "large" ? "?size=large" : ""}`;
export const setPicture = (code: string): string => `/media/sets/${encodeURIComponent(code)}`;
