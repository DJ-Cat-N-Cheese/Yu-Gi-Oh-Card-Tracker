import { queryOptions, useQueryClient } from "@tanstack/react-query";

import { api, take } from "../../api/client";
import { useChange } from "../../data/change";
import { cardsOf, type Item, mine, sayStep, useStep } from "../../data/scan";
import { say } from "../say";
import type { Answer, Asked, Question } from "./answer";

export const MOST = 1000;
export interface ListQuestion {
  state: "pending" | "skipped";
  reason?: Asked | undefined;
  source?: "scan" | "import" | undefined;
  text: string;
}

export const questionsQuery = ({ state, reason, source, text }: ListQuestion) => queryOptions({
  queryKey: ["review", "list", state, reason, source, text],
  queryFn: ({ signal }) => take(api.GET("/api/v1/review/items", { params: { query: { state, limit: MOST, ...(reason && { reason }), ...(source && { source }), ...(text && { q: text }) } }, signal })),
});
export const detailsQuery = (id: string) => queryOptions({
  queryKey: ["review", "item", id],
  queryFn: ({ signal }) => take(api.GET("/api/v1/review/items/{item_id}", { params: { path: { item_id: id } }, signal })),
});
export const groupsQuery = queryOptions({
  queryKey: ["review", "groups"],
  queryFn: async ({ signal }) => (await take(api.GET("/api/v1/review/groups", { signal }))).groups,
});
export const printingsQuery = (card: number) => queryOptions({
  queryKey: ["scan", "printings", card],
  queryFn: async ({ signal }) => (await take(api.GET("/api/v1/scan/printings", { params: { query: { card_id: card } }, signal }))).printings,
});

const REFRESHES = ["scan", "review"] as const;
const seen = (items: readonly Pick<Item, "id" | "revision">[]) => items.map(({ id, revision }) => ({ id, revision }));
const nameOf = (item: Pick<Item, "name">): string => item.name ?? "Card";

export interface Given {
  items: readonly Pick<Item, "id" | "revision" | "name">[];
  answer: Answer;
  /** The edition in the answer counts for the other cards of the session too. One step, so one Undo takes back all of it. */
  forAll?: boolean;
}

/**
 * Answers one card, or several equal ones with the same words: then all or none. `inWindow`: that says it once nothing more is open.
 * `onAsked`: the answer made it the same as the card beside it, so now it is asked whether it is one more copy.
 */
export function useAnswer(onDone: (ids: string[], given: Given) => void, onAsked: () => void, onNotSaved?: (error: unknown) => void, inWindow = false) {
  const client = useQueryClient();
  return useStep({
    send: async ({ items, answer: { quantity, ...answer }, forAll = false }: Given, once) => {
      const whole = { not_in_catalog: false, edition_for_all: forAll, ...answer };
      const [only, ...more] = items;
      if (more.length > 0) return take(api.POST("/api/v1/review/batch", { body: { action: "resolve", items: seen(items), answer: whole, min_confidence: 1 }, headers: mine(once) }));
      return take(api.POST("/api/v1/review/items/{item_id}/resolve", {
        params: { path: { item_id: only!.id } }, body: { ...whole, revision: only!.revision, ...(quantity && { quantity }) }, headers: mine(once),
      }));
    },
    refreshes: REFRESHES,
    onNotSaved: ({ error }) => onNotSaved?.(error),
    onSaved: (saved, given) => {
      const { items, answer: { first_edition: first }, forAll } = given;
      const answered = saved?.items[0];
      const what = items.length > 1 ? `${cardsOf(items.length)} answered` : [nameOf(answered ?? items[0]!), answered?.set_code, answered?.rarity, typeof first === "boolean" && `${first ? "1st Edition" : "Unlimited"}${forAll ? " for all" : ""}`].filter(Boolean).join(", ");
      sayStep(client, what, answered?.undo_id, inWindow && answered?.state === "ready");
      const open = new Set(saved?.items.filter(({ state }) => state === "needs_review").map(({ id }) => id));
      const done = items.map(({ id }) => id).filter((id) => !open.has(id));
      if (open.size > 0) onAsked();
      if (done.length > 0) onDone(done, given);
    },
  });
}

/** "Yes, one more copy", while more about it is open: says only that. The card then asks the rest. */
export function useOneMoreCopy(onReady: (ids: string[]) => void, inWindow: boolean) {
  const client = useQueryClient();
  return useStep({
    send: (items: readonly Pick<Item, "id" | "revision" | "name">[], once) =>
      take(api.POST("/api/v1/review/batch", { body: { action: "one_more_copy", items: seen(items), min_confidence: 1 }, headers: mine(once) })),
    refreshes: REFRESHES,
    onSaved: (saved, items) => {
      sayStep(client, items.length > 1 ? `${cardsOf(items.length)} counted` : `${nameOf(items[0]!)} counted`, saved?.undo_id, inWindow && saved?.items[0]?.state === "ready");
      const ready = saved?.items.filter(({ state }) => state === "ready").map(({ id }) => id) ?? [];
      if (ready.length > 0) onReady(ready);
    },
  });
}

export function useSkip(onDone: (ids: string[]) => void) {
  const client = useQueryClient();
  return useStep({
    send: ({ id }: Question, once) => take(api.POST("/api/v1/review/items/{item_id}/skip", { params: { path: { item_id: id } }, headers: mine(once) })),
    refreshes: REFRESHES,
    onSaved: (saved, item) => {
      sayStep(client, `${nameOf(item)} skipped`, saved?.undo_id);
      onDone([item.id]);
    },
  });
}

export function useDiscard(onDone: (ids: string[]) => void) {
  const client = useQueryClient();
  return useStep({
    send: (items: readonly Pick<Item, "id" | "revision" | "name">[], once) =>
      take(api.POST("/api/v1/review/batch", { body: { action: "discard", items: seen(items), min_confidence: 1 }, headers: mine(once) })),
    refreshes: REFRESHES,
    onSaved: (saved, items) => {
      sayStep(client, items.length > 1 ? `${cardsOf(items.length)} discarded` : `${nameOf(items[0]!)} discarded`, saved?.undo_id);
      onDone(items.map(({ id }) => id));
    },
  });
}

const SURE = 0.9;
/** Questions of the older scan page about which nothing is open: may be accepted together. */
export const isClear = ({ can_accept, confidence }: Question): boolean => can_accept && (confidence ?? 0) >= SURE;

export function useAcceptClear() {
  const client = useQueryClient();
  return useStep({
    send: (items: readonly Question[], once) => take(api.POST("/api/v1/review/batch", { body: { action: "accept_confident", items: seen(items), min_confidence: SURE }, headers: mine(once) })),
    refreshes: REFRESHES,
    onSaved: (saved, items) => sayStep(client, `${cardsOf(saved?.changed ?? items.length)} accepted`, saved?.undo_id),
  });
}

export function useDeletePictures() {
  return useChange({
    send: (_: "answered", once) => take(api.DELETE("/api/v1/review/frames", { params: { query: { completed: true } }, headers: mine(once) })),
    refreshes: REFRESHES,
    onSaved: (done) => say(done ? `${done.deleted.toLocaleString("en-US")} camera pictures deleted` : "Camera pictures deleted"),
  });
}
