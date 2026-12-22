/**
 * Lower case, without accents and signs: `Blauäugiger w. Drache` becomes `blauaugiger w drache`. As on the server, which
 * keeps only a to z and digits: here the letters of every script stay, since decks and storages may be named in any.
 */
export function fold(text: string): string {
  return text
    .replaceAll(/[ßẞ]/g, "ss")
    .replaceAll(/[øØ]/g, "o")
    .replaceAll(/[æÆ]/g, "ae")
    .replaceAll(/[œŒ]/g, "oe")
    .replaceAll(/[łŁ]/g, "l")
    .replaceAll(/[đĐ]/g, "d")
    .normalize("NFKD")
    .replaceAll(/\p{Mn}/gu, "")
    .toLowerCase()
    .replaceAll(/[^\p{L}\p{N}]+/gu, " ")
    .trim();
}

const moment = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });

/** `on 21 Dec 2026, 22:10`, in the time of this device. */
export const timeWords = (iso: string): string => `on ${moment.format(new Date(iso))}`;

export function sizeWords(bytes: number): string {
  if (bytes < 1_000_000) return `${Math.ceil(bytes / 1000)} KB`;
  return bytes < 1_000_000_000 ? `${Math.round(bytes / 1_000_000)} MB` : `${(bytes / 1_000_000_000).toFixed(1)} GB`;
}
