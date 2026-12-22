import { queryOptions } from "@tanstack/react-query";

import { api, take } from "../../api/client";
import { cardPicture } from "../../data/addresses";
import { printingOfCatalog, printingOfStack } from "../../data/exactPrinting";
import type { Library } from "../../data/library";
import { type PictureOverview, samePrinting, scansOf, tilePicture } from "../../data/query/pictures";

/** Which printings have a picture of their own or scans. Loaded again when a scan changes; without it the list shows the catalog. */
export const overviewQuery = queryOptions({
  queryKey: ["images", "overview"],
  queryFn: ({ signal }) => take(api.GET("/api/v1/card-pictures", { signal })),
});

export interface RowPicture {
  address: string | undefined;
  scans: { count: number; poor: boolean } | undefined;
}

/**
 * The picture of a card, a printing or a stack, and the mark for own scans. A card as such shows its catalog picture.
 * An own scan is only shown if that was chosen, and only for exactly this printing.
 */
export function rowPicture(library: Library, overview: PictureOverview | undefined, card: number, printing: number, stacks: readonly number[], { asCard, ownScans }: { asCard: boolean; ownScans: boolean }): RowPicture {
  const { cards, printings } = library;
  const id = cards.id[card]!;
  const main = cards.images[card]![0];
  if (main === undefined) return { address: undefined, scans: undefined };
  const owned = stacks.filter((stack) => library.stacks.quantity[stack]! > 0).map((stack) => printingOfStack(library, stack));
  const { scans, poor } = scansOf(overview, id, main, owned);
  const mark = scans > 0 ? { count: scans, poor: poor > 0 } : undefined;
  if (asCard || printing < 0) return { address: cardPicture(tilePicture(overview, id, main, main, []).picture), scans: mark };
  const exact = owned.length > 0 ? owned : [printingOfCatalog(library, printing)];
  const own = ownScans ? overview?.scans.find((one) => one.card_id === id && exact.every((other) => samePrinting(one, other, main))) : undefined;
  if (own) return { address: `/api/v1/card-scans/${own.scan_id}/picture?size=small`, scans: mark };
  return { address: cardPicture(tilePicture(overview, id, printings.image[printing] ?? main, main, exact).picture), scans: mark };
}
