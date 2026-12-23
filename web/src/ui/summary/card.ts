/** `data-card` from the address of a card's page: the passcode, and the printing if somebody chose it. */
export const cardOfAddress = (address: string): string | undefined => (address.startsWith("/cards/") ? address.slice("/cards/".length) : undefined);

/** Reads it. `printing`: its id, as `idOfPrinting`. From a list of cards nobody chose the printing in the address. */
export function readCard(name: string): { id: number; printing: string | undefined } {
  const [id, printing] = name.split("?");
  return { id: Number(id), printing: printing === undefined || printing.endsWith("&by=card") ? undefined : printing };
}
