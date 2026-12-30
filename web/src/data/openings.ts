import { type QueryClient, queryOptions, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { api, take } from "../api/client";
import { ApiError } from "../api/errors";
import type { components } from "../api/schema";
import { say } from "../ui/say";
import { useChange } from "./change";
import { productPhoto } from "./addresses";
import type { QueryArea } from "./keys";
import { useLive } from "./live";
import { cardsOf, type Item, mine, sayStep } from "./scan";
import type { NotSaved } from "./tries";
import { sayDone } from "./undo";

/* Sealed products that are being opened: what the pages for them and for scanning both need. */
type Schemas = components["schemas"];
export type Opening = Schemas["OpeningOut"];
export type OpeningDetail = Schemas["OpeningDetail"];
export type Pull = Schemas["PullOut"];
export type Pack = Schemas["PackOut"];

/** All of them, the one used last first. */
export const openingsQuery = queryOptions({
  queryKey: ["sealed", "openings"],
  queryFn: async ({ signal }) => (await take(api.GET("/api/v1/openings", { params: { query: { status: "all" } }, signal }))).openings,
});
export const openingQuery = (id: string) => queryOptions({
  queryKey: ["sealed", "opening", id],
  queryFn: ({ signal }) => take(api.GET("/api/v1/openings/{opening_id}", { params: { path: { opening_id: id } }, signal })),
});
/** The address of the own picture of the product that an opening is from. */
export const ownPicture = ({ product_id: product, picture }: Pick<Opening, "product_id" | "picture">): string | undefined => (product && picture ? productPhoto(product, picture) : undefined);
export const isRunning = ({ status }: Pick<Opening, "status">): boolean => status !== "finished";
export const openingAddress = (id: string): string => `/sealed/openings/${encodeURIComponent(id)}`;

/** Cards scanned on any device show at once, not with the next round of news. */
export function useOpeningNews(): void {
  const client = useQueryClient();
  useLive("openings", ({ type }) => {
    void client.invalidateQueries({ queryKey: ["sealed"] });
    if (type === "scan_target.changed") void client.invalidateQueries({ queryKey: ["scan"] });
  });
}

/** Amounts come as text with two digits. They are added as whole cents, never as fractions. */
export const centsOf = (amount: string | null | undefined): number | null => (amount === null || amount === undefined ? null : Math.round(Number(amount) * 100));

/** What the cards of a pack were worth on the opening day; `atLeast`: one of them has no price. */
export function packWorth(pulls: readonly Pull[], pack: number): { cents: number; atLeast: boolean } {
  let cents = 0;
  let atLeast = false;
  for (const pull of pulls) {
    if (pull.pack !== pack) continue;
    const own = pull.estimated ? null : centsOf(pull.value?.amount);
    if (own === null) atLeast = true;
    else cents += own;
  }
  return { cents, atLeast };
}

/** The picture of a recorded card. */
export function imageOf({ item: { info } }: Pick<Pull, "item">): number | null {
  const { image_id: image, card_id: card } = (info ?? {}) as { image_id?: unknown; card_id?: unknown };
  return typeof image === "number" ? image : typeof card === "number" ? card : null;
}

/** Into which product cards are scanned, on every device. `null`: into none. */
export function useScanInto(onSaved?: () => void) {
  return useChange({
    send: (opening: string | null, once) => take(api.PUT("/api/v1/openings/scan-target", { body: { opening_id: opening }, headers: once })),
    refreshes: ["scan", "sealed"],
    ...(onSaved && { onSaved }),
  });
}

export interface From {
  items: readonly Pick<Item, "id" | "revision" | "name">[];
  /** `null`: from no opened product. */
  opening: string | null;
  pack?: number | undefined;
  /** It is the copy that was ordered in this purchase. */
  order?: string | undefined;
  /** What it is called there, for the message: `Display 1, pack 10`. */
  name: string;
  /** The next cards go there too, without a question. */
  keep?: boolean | undefined;
}

/** Says from which opened product scanned cards are. Those that are saved already move there. `inWindow`: that says it. */
export function useSayFrom(onSaved: (ids: string[], step?: string | null) => void, inWindow = false) {
  const client = useQueryClient();
  const into = useScanInto();
  return useChange({
    send: ({ items, opening, pack, order }: From, once) => take(api.POST("/api/v1/scan/items/product", {
      body: { items: items.map(({ id, revision }) => ({ id, revision })), opening_id: opening, ...(pack !== undefined && { pack }), ...(order && { order_lot_id: order }) }, headers: mine(once),
    })),
    refreshes: ["scan", "review", "sealed"],
    onSaved: (saved, { items, name, opening, keep }) => {
      const [only, ...more] = items;
      const text = `${more.length > 0 ? cardsOf(items.length) : (only?.name ?? "Card")}: ${name}`;
      if (saved?.operation_id) sayDone(client, text, { undo_id: saved.operation_id });
      else sayStep(client, text, saved?.undo_id, inWindow);
      if (keep && opening) into.run(opening);
      onSaved(items.map(({ id }) => id), saved?.undo_id);
    },
  });
}

/** Every change to sealed products and openings: says what was done, offers Undo, and passes on what the server warns of. */
export function useLedgerChange<Input, Output extends { operation_id: string | null; warnings?: string[] }>(
  send: (input: Input, key: { "Idempotency-Key": string }) => Promise<Output>, text: (input: Input, saved: Output | undefined) => string, onSaved?: (saved: Output | undefined, input: Input) => void,
  also: readonly QueryArea[] = [],
) {
  const client: QueryClient = useQueryClient();
  return useChange<Input, Output>({
    send, refreshes: ["sealed", "purchases", "scan", "review", ...also],
    onSaved: (saved, input) => {
      const { operation_ids: several } = (saved ?? {}) as { operation_ids?: string[] };
      sayDone(client, text(input, saved), saved && (several ? { undo_ids: several } : { undo_id: saved.operation_id }));
      saved?.warnings?.forEach((warning) => say(warning, { bad: true }));
      onSaved?.(saved, input);
    },
  });
}

/**
 * For a window that does one thing. As long as nobody knows whether it was done, every press repeats exactly that one:
 * with a changed field it would be another change, and both could be saved.
 */
export const onceKnown = <Input>(change: { problem: NotSaved | undefined; again: () => void; run: (input: Input) => void }) =>
  (input: Input): void => (change.problem?.saved === "unknown" ? change.again() : change.run(input));

/** What a window is about, for as long as nobody knows whether it was done; also if it was closed and opened for something else. */
export function useHeld<Value>(value: Value, change: { problem: NotSaved | undefined }): Value {
  const [held, setHeld] = useState(() => value);
  const isUnknown = change.problem?.saved === "unknown";
  if (!isUnknown && !Object.is(held, value)) setHeld(() => value);
  return isUnknown ? held : value;
}

/** What follows the change that counts. If the server refuses it, the change stays, and `text` says what is missing. */
export async function besides(work: Promise<unknown>, text: string): Promise<string[]> {
  try {
    await work;
    return [];
  } catch (error) {
    if (error instanceof ApiError) return [`${text} ${error.message}`];
    throw error;
  }
}

/** One press can need several requests. Each has its own key, so that a repeated one is still the same. */
export const step = (key: { "Idempotency-Key": string }, name: string) => ({ "Idempotency-Key": `${key["Idempotency-Key"]}-${name}` });

/**
 * What a window works with is what was there when it opened. If an answer gets lost, the page loads the new state behind
 * the window; with that, the repeated press would be another request, and the server would do it a second time.
 */
export function useAsOpened<Value>(open: boolean, value: Value | undefined): Value | undefined {
  const [kept, setKept] = useState<{ open: boolean; value: Value | undefined }>({ open: false, value: undefined });
  if (open !== kept.open || (open && kept.value === undefined && value !== undefined)) setKept({ open, value: open ? value : kept.value });
  return kept.value;
}
