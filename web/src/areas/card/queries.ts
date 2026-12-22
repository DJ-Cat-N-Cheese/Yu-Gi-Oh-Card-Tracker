import { queryOptions } from "@tanstack/react-query";

import { api, take } from "../../api/client";
import type { components } from "../../api/schema";
import type { Library } from "../../data/library";

export type Schemas = components["schemas"];
export type FullCard = Schemas["ApiCard"];
/** Of a printing that somebody typed in. An update of the catalog may bring it. */
export const NOT_LISTED = "Not in the catalog";

/** What the compact catalog leaves out: the type line, and the names under which the server knows the printings. */
export const fullCardQuery = (cardId: number) =>
  queryOptions({
    queryKey: ["app", "card", cardId],
    queryFn: ({ signal }) => take(api.GET("/api/v1/db/cards/{card_id}", { params: { path: { card_id: cardId } }, signal })),
  });

/** The newest price of every source, for the card and all its printings. */
export const latestPricesQuery = (cardId: number) =>
  queryOptions({
    queryKey: ["app", "latest-prices", cardId],
    queryFn: ({ signal }) => take(api.GET("/api/v1/prices/latest", { params: { query: { card_id: String(cardId) } }, signal })),
  });

/** The "Language of card texts" of the settings. */
export const textLanguageQuery = queryOptions({
  queryKey: ["settings", "text-language"],
  queryFn: async ({ signal }) => (await take(api.GET("/api/v1/settings", { signal }))).app.language as string,
});

export type Purchase = Schemas["CardPurchase"];

/** `file`: with how many of the copies lie in this collection. */
export const cardPurchasesQuery = (cardId: number, file: string | undefined) =>
  queryOptions({
    queryKey: ["purchases", "card", cardId, file],
    queryFn: ({ signal }) => take(api.GET("/api/v1/purchases/cards/{card_id}", { params: { path: { card_id: cardId }, query: { collection: file } }, signal })),
  });

export const decksQuery = queryOptions({
  queryKey: ["decks", "list"],
  queryFn: ({ signal }) => take(api.GET("/api/v1/decks", { params: { query: { include_subfolders: true } }, signal })),
});

export const deckQuery = (folder: string, filename: string) =>
  queryOptions({
    queryKey: ["decks", "one", folder, filename],
    queryFn: ({ signal }) => take(api.GET("/api/v1/decks/{filename}", { params: { path: { filename }, query: { folder } }, signal })),
  });

/** The server's id of a printing; undefined for one that is only in the collection. */
export function variantOf(library: Library, printing: number, full: FullCard | undefined): string | undefined {
  const { printings, rarities, cards } = library;
  const main = cards.images[printings.card[printing]!]![0];
  const code = printings.code[printing]!.toUpperCase();
  const rarity = rarities[printings.rarity[printing]!]!.label.toLowerCase();
  const same = (full?.card_sets ?? []).filter((one) => one.set_code.toUpperCase() === code && one.set_rarity.toLowerCase() === rarity);
  const image = printings.image[printing] ?? main;
  return (same.find((one) => (one.card_image_id ?? main) === image) ?? (same.length === 1 ? same[0] : undefined))?.variant_id ?? undefined;
}

/** `LCKC-EN001, Ultra Rare, artwork 2`: the artwork only where the card has several. */
export function printingWords(library: Library, printing: number): string {
  const { printings, rarities } = library;
  return [printings.code[printing], rarities[printings.rarity[printing]!]!.label, artworkWords(library, printing)].filter(Boolean).join(", ");
}
export function artworkWords({ printings, cards }: Library, printing: number): string {
  const images = cards.images[printings.card[printing]!]!;
  const number = images.indexOf(printings.image[printing] ?? images[0]!);
  return images.length > 1 && number >= 0 ? `artwork ${number + 1}` : "";
}
