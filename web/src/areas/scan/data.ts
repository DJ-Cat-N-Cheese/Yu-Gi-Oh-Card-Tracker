import { notifyManager, type QueryClient, queryOptions, useQueryClient } from "@tanstack/react-query";
import { useEffect, useEffectEvent } from "react";

import { api, take } from "../../api/client";
import { ApiError, messageOf } from "../../api/errors";
import type { components } from "../../api/schema";
import { useChange } from "../../data/change";
import { groupOf, type Library, printingPrice } from "../../data/library";
import type { PriceValue } from "../../data/money";
import { savingNow } from "../../data/lastUndo";
import { collectionName } from "../../data/openCollection";
import { cardsOf, DEVICE, type Item, mine, sayAnswered, sayStep, sessionQuery, useStep } from "../../data/scan";
import { asking, chosen, noLongerWaiting, type Settings, type SettingsChange, withoutRefused, withWaiting } from "../../data/scanSettings";
import { withoutRegion } from "../../data/setCodes";
import { sayDone } from "../../data/undo";
import { say } from "../../ui/say";
import type { CaptureMeta } from "./capture";
import { editionWord } from "./list";

type Schemas = components["schemas"];
export type { Settings, SettingsChange };

export const printingsQuery = (card: number) => queryOptions({
  queryKey: ["scan", "printings", card],
  queryFn: async ({ signal }) => (await take(api.GET("/api/v1/scan/printings", { params: { query: { card_id: card } }, signal }))).printings,
});

/** Settings on their way to the server, from everywhere on the page. One after the other, so that the last choice wins. */
let saving: Promise<unknown> = Promise.resolve();
let refused = 0;
export type NewPlace = NonNullable<CaptureMeta["place"]>;
/**
 * Where a card goes that is scanned at this moment: what the page shows. A picture waits for this before it is sent, so
 * that no card goes to the old place while the new one is being saved, or to one that the server refuses.
 */
export async function placeOfNewCard(client: QueryClient): Promise<NewPlace | undefined> {
  const settings = client.getQueryData(sessionQuery.queryKey)?.settings;
  const before = refused;
  await saving;
  if (refused !== before) return placeOfNewCard(client); // what is shown now may still be on its way
  if (!settings) return undefined;
  const { defaults: { condition, storage }, auto_slot: { enabled, page, slot } } = settings;
  return { condition, storage, slot: enabled ? { page, slot } : null };
}

/** Saves settings at once and shows them before the answer. If the server refuses, the page shows the true ones again. */
export function useSettings(): (change: SettingsChange) => void {
  const client = useQueryClient();
  return (change) => saveSettings(client, change);
}

export function saveSettings(client: QueryClient, change: SettingsChange): void {
  const { queryKey } = sessionQuery;
  void client.cancelQueries({ queryKey });
  client.setQueryData(queryKey, (shown) => chosen(shown, change));
  // The page hears of the choice a turn later, on a busy one after the answer. A field that shows what was typed only
  // hears of a change, so the choice has to be told before the answer takes its place.
  const told = new Promise<void>((done) => notifyManager.schedule(done));
  let asked = 0;
  const answer = savingNow(saving.then(() => {
    asked = asking();
    return take(api.PATCH("/api/v1/scan/session", { params: { query: { device_id: DEVICE } }, body: change, headers: mine() }));
  }));
  saving = (async () => {
    try {
      const session = await answer;
      await told;
      noLongerWaiting(change);
      client.setQueryData(queryKey, withWaiting(session, asked));
      sayAnswered(client, session);
      sayTaken(change, session.settings.auto_slot, client.getQueryData(queryKey)?.settings.auto_slot);
    } catch (error) {
      await told;
      noLongerWaiting(change);
      say(`Not saved. ${messageOf(error)}`, { bad: true });
      client.setQueryData(queryKey, (shown) => shown && withoutRefused(shown));
      refused++;
      void client.invalidateQueries({ queryKey });
    }
  })();
}

/** A card has the slot that was typed, so the server went on to a free one. Not while a later choice is on its way. */
function sayTaken({ auto_slot: typed }: SettingsChange, now: Settings["auto_slot"], shown: Settings["auto_slot"] | undefined): void {
  if (!typed?.page || !typed.slot || !now.enabled || (typed.page === now.page && typed.slot === now.slot)) return;
  if (shown?.page === now.page && shown.slot === now.slot) say(`Page ${typed.page}, slot ${typed.slot} is taken. Next free: page ${now.page}, slot ${now.slot}`);
}

const REFRESHES = ["scan", "review"] as const;

export function useItemsChange(onDone?: () => void, onNotSaved?: () => void) {
  const client = useQueryClient();
  return useStep({
    send: (body: Schemas["ScanItemsBatch"], once) => take(api.POST("/api/v1/scan/items/batch", { body, headers: mine(once) })),
    refreshes: REFRESHES,
    onSaved: (saved, { action, items }) => {
      const word = action !== "change" ? "removed from the session" : "changed";
      sayStep(client, `${cardsOf(items.length)} ${word}`, saved?.undo_id);
      onDone?.();
    },
    onNotSaved: () => onNotSaved?.(),
  });
}

/** The line goes, and only then the card is taken once more: a picture that comes before would still belong to it. */
export function useTakeAgain(onGone: (item: Item) => void) {
  const client = useQueryClient();
  return useChange({
    send: ({ id, revision }: Item, once) => take(api.POST("/api/v1/scan/items/batch", { body: { action: "take_again", items: [{ id, revision }] }, headers: mine(once) })),
    refreshes: REFRESHES,
    onSaved: (saved, item) => {
      sayStep(client, "1 card removed from the session", saved?.undo_id);
      onGone(item);
    },
  });
}

export function useOneMore() {
  const client = useQueryClient();
  return useStep({
    send: ({ id, again }: Item & { again?: string | null }, once) => take(api.POST("/api/v1/scan/items/{item_id}/copy", { params: { path: { item_id: id }, query: { ...(again && { seen_again: again }) } }, headers: mine(once) })),
    refreshes: REFRESHES,
    // The answer is the card itself if this time was counted already.
    onSaved: (saved, { id, name }) => saved?.id !== id && sayStep(client, `One more ${name ?? "card"}`, saved?.undo_id),
  });
}

/** "Same card again?" answered with yes: it is saved as one more copy. */
export function useSameAgain() {
  const client = useQueryClient();
  return useStep({
    send: ({ id, revision }: Item, once) => take(api.POST("/api/v1/review/items/{item_id}/resolve", { params: { path: { item_id: id } }, body: { revision, not_in_catalog: false, edition_for_all: false }, headers: mine(once) })),
    refreshes: REFRESHES,
    onSaved: (saved, { name }) => sayStep(client, `One more ${name ?? "card"}`, saved?.items[0]?.undo_id),
  });
}

/** Yes to the only printing that goes with what was read. */
export function useAgree() {
  const client = useQueryClient();
  return useChange({
    send: ({ id, revision, card_id, fits }: Item, once) => {
      const { set_code, rarity, image_id, variant_id, language, first_edition } = fits!;
      return take(api.POST("/api/v1/review/items/{item_id}/resolve", {
        params: { path: { item_id: id } }, headers: mine(once),
        body: { revision, card_id, set_code, rarity, image_id, variant_id, language, first_edition, not_in_catalog: false, edition_for_all: false },
      }));
    },
    refreshes: REFRESHES,
    onSaved: (saved, { name, fits }) => sayStep(client, [name, fits?.set_code, fits?.rarity, fits && editionWord(fits.first_edition)].filter(Boolean).join(", "), saved?.items[0]?.undo_id),
  });
}

/** What becomes of a picture that could not be read. */
export function usePictureStep() {
  const client = useQueryClient();
  return useStep({
    send: ({ id, action }: { id: string; action: Schemas["CaptureAction"]["action"] }, once) =>
      take(api.POST("/api/v1/scan/captures/{capture_id}", { params: { path: { capture_id: id } }, body: { action }, headers: mine(once) })),
    refreshes: REFRESHES,
    onSaved: (saved, { action }) => {
      if (action !== "try_again") sayStep(client, action === "ask" ? "Picture sent to Review" : "Picture discarded", saved?.undo_id);
    },
  });
}

/** For a card that was saved by itself: out of the collection and its pack. The others only leave the list. */
export function useTakeOut() {
  const client = useQueryClient();
  return useStep({
    send: ({ id, revision }: Item, once) => take(api.POST("/api/v1/scan/items/{item_id}/take-out", { params: { path: { item_id: id } }, body: { revision }, headers: mine(once) })),
    refreshes: [...REFRESHES, "sealed", "collections"],
    onSaved: (saved, { name }) => sayDone(client, `${name ?? "Card"} removed from the collection`, saved && { undo_id: saved.operation_id }),
  });
}

export function useClear() {
  const client = useQueryClient();
  return useStep({
    send: ({ everything = false }: { count: number; everything?: boolean }, once) => take(api.DELETE("/api/v1/scan/session", { params: { query: { everything } }, headers: mine(once) })),
    refreshes: REFRESHES,
    onSaved: (cleared, { count }) => sayStep(client, `${cardsOf(cleared?.removed ?? count)} removed from the session`, cleared?.undo_id),
  });
}

/** Saves exactly the cards that were shown. Only the answer of the server says that they are saved. */
export function useSave(onSaved?: () => void) {
  const client = useQueryClient();
  return useStep({
    send: async (body: Schemas["ScanSaveRequest"], once) => {
      try {
        return await take(api.POST("/api/v1/scan/session/commit", { body, headers: mine(once) }));
      } catch (error) {
        if (error instanceof ApiError && error.code === "already_saved") return "elsewhere" as const;
        throw error;
      }
    },
    refreshes: [...REFRESHES, "collections"],
    onSaved: (saved, { items, collection }) => {
      if (saved === "elsewhere") return void say("Already saved.");
      const text = `${cardsOf(saved?.cards ?? items.length)} saved to ${collectionName(saved?.collection ?? collection ?? "the collection")}${saved?.in_review ? `, ${saved.in_review.toLocaleString("en-US")} still in Review` : ""}`;
      sayDone(client, text, saved && { undo_id: saved.operation_id });
      saved?.warnings.forEach((warning) => say(warning, { bad: true }));
      onSaved?.();
    },
  });
}

/** After a damaged session file: whether cards of the older scan page are taken over. */
export function useOlderCards() {
  return useChange({
    send: (action: "take" | "leave", once) => take(api.POST("/api/v1/scan/session/older", { body: { action }, headers: mine(once) })),
    refreshes: REFRESHES,
    onSaved: (_, action) => say(action === "take" ? "Older cards taken over" : "Older cards left out"),
  });
}

export const seen = (items: readonly Item[]): Schemas["ItemSeen"][] => items.map(({ id, revision }) => ({ id, revision }));

/** For what has to be given back when the page is left or closed. */
export function useLeaving(work: () => void): void {
  const latest = useEffectEvent(work);
  useEffect(() => {
    const leave = () => latest();
    window.addEventListener("pagehide", leave);
    return () => {
      window.removeEventListener("pagehide", leave);
      leave();
    };
  }, []);
}

// ---------------------------------------------------------------- what the catalog knows about a scanned card
/** Undefined while prices load. A printing the catalog lists in no region has no price; another one is never shown for it. */
export function priceOf(library: Library | undefined, item: Pick<Item, "card_id" | "set_code" | "rarity" | "image_id">): PriceValue | undefined {
  if (!library) return undefined;
  const card = item.card_id === null ? undefined : library.cardOf.get(item.card_id);
  const { printings, rarities, vocabulary } = library;
  const code = withoutRegion((item.set_code ?? "").toUpperCase(), vocabulary.regions);
  const same = card === undefined || !item.set_code ? [] : [...groupOf(library.printingsOfCard, card)].filter(
    (printing) => withoutRegion(printings.code[printing]!.toUpperCase(), vocabulary.regions) === code
      && rarities[printings.rarity[printing]!]!.label.toLowerCase() === item.rarity?.toLowerCase()
      && (printings.image[printing] === null || item.image_id === null || printings.image[printing] === item.image_id),
  );
  const exact = same.find((printing) => printings.code[printing] === item.set_code);
  return printingPrice(library, exact ?? same[0] ?? -1);
}
