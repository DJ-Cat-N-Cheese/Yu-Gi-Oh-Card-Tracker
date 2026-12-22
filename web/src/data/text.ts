/** Lower case, without accents and signs: `Blauäugiger w. Drache` becomes `blauaugiger w drache`. As on the server. */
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
    .replaceAll(/[^a-z0-9]+/g, " ")
    .trim();
}
