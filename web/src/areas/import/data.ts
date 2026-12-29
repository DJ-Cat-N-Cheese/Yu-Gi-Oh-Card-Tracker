import { type QueryClient, infiniteQueryOptions, keepPreviousData, queryOptions, useQueryClient, useIsMutating } from "@tanstack/react-query";

import { api, take } from "../../api/client";
import { ApiError, ConnectionError } from "../../api/errors";
import type { components } from "../../api/schema";
import { type Once, useChange } from "../../data/change";
import { collectionName } from "../../data/openCollection";
import { sayDone } from "../../data/undo";
import { focusNextPage } from "../../ui/Page";
import { say } from "../../ui/say";
import { savedWords } from "./words";

type Schemas = components["schemas"];
export type Draft = Schemas["ImportOut"];
export type Head = Schemas["ImportHead"];
export type ImportRow = Schemas["RowOut"];
/** Only what is changed. */
export type RowChange = Partial<Schemas["RowChange"]>;
export type RowFilter = Schemas["RowFilter"];
export type RowNew = Schemas["RowNew"];
export type DraftChange = Schemas["DraftChange"];
export type Amount = Schemas["AmountOut"];
export type Order = "position" | "name" | "set" | "quantity" | "price" | "status";

export const listQuery = queryOptions({
  queryKey: ["imports", "list"],
  queryFn: ({ signal }) => take(api.GET("/api/v1/imports", { signal })),
});

const draftKey = (id: string) => ["imports", id, "draft"] as const;
export const draftQuery = (id: string) => queryOptions({
  queryKey: draftKey(id),
  queryFn: ({ signal }) => take(api.GET("/api/v1/imports/{import_id}", { params: { path: { import_id: id } }, signal })),
});

const PAGE = 200;
/** Everything the filter shows, a part at a time. */
export const rowsQuery = (id: string, filter: RowFilter, sort: Order) => infiniteQueryOptions({
  queryKey: ["imports", id, "rows", filter, sort],
  queryFn: ({ signal, pageParam }) => {
    const query = Object.fromEntries(Object.entries(filter).filter(([, value]) => value !== null && value !== undefined));
    return take(api.GET("/api/v1/imports/{import_id}/rows", { params: { path: { import_id: id }, query: { ...query, sort, limit: PAGE, offset: pageParam } }, signal }));
  },
  initialPageParam: 0,
  getNextPageParam: ({ total }, pages) => {
    const there = pages.reduce((sum, { rows }) => sum + rows.length, 0);
    return there < total ? there : undefined;
  },
  placeholderData: keepPreviousData,
});

/** One row with the revision it belongs to, also after it has left the list that a filter shows. */
export const rowQuery = (id: string, row: number) => queryOptions({
  queryKey: ["imports", id, "row", row],
  queryFn: ({ signal }) => take(api.GET("/api/v1/imports/{import_id}/rows/{row_id}", { params: { path: { import_id: id, row_id: row } }, signal })),
});
export type SeenRow = Schemas["RowSeen"];

/** How many rows have something that was assumed while reading, or were corrected. */
export const countQuery = (id: string, what: "noted" | "edited") => queryOptions({
  queryKey: ["imports", id, "count", what],
  queryFn: async ({ signal }) => (await take(api.GET("/api/v1/imports/{import_id}/rows", { params: { path: { import_id: id }, query: { [what]: true, limit: 1 } }, signal }))).total,
});

export const removalsQuery = (id: string) => infiniteQueryOptions({
  queryKey: ["imports", id, "removals"],
  queryFn: ({ signal, pageParam }) => take(api.GET("/api/v1/imports/{import_id}/removals", { params: { path: { import_id: id }, query: { limit: PAGE, offset: pageParam } }, signal })),
  initialPageParam: 0,
  getNextPageParam: ({ total }, pages) => {
    const there = pages.reduce((sum, { stacks }) => sum + stacks.length, 0);
    return there < total ? there : undefined;
  },
});

export const rowPrintingsQuery = (id: string, row: number) => queryOptions({
  queryKey: ["imports", id, "printings", row],
  queryFn: async ({ signal }) => (await take(api.GET("/api/v1/imports/{import_id}/rows/{row_id}/printings", { params: { path: { import_id: id, row_id: row } }, signal }))).printings,
});

/**
 * The server's reasons as whole sentences. An import that changed meanwhile can never be saved as it was shown, so the
 * note offers no "Try again"; the page shows the new state.
 */
export async function told<Output>(call: Promise<Output>): Promise<Output> {
  try {
    return await call;
  } catch (error) {
    if (!(error instanceof ApiError) || error.status >= 500) throw error;
    const text = error.code === "revision_changed" ? "This import was changed somewhere else. Look at it again." : error.message;
    const detail = `${text.charAt(0).toUpperCase()}${text.slice(1)}${/[.!?]$/.test(text) ? "" : "."}`;
    throw new ApiError(error.status, { code: error.code === "conflict" ? "revision_changed" : error.code, detail }, error.answersKey ? new Headers({ "Idempotency-Replayed": "true" }) : undefined);
  }
}

/** Large files are read by the browser itself, without a copy as text in between. */
const base64 = (file: File) => new Promise<string>((resolve, reject) => {
  const reader = new FileReader();
  reader.addEventListener("load", () => resolve((reader.result as string).split(",", 2)[1] ?? ""));
  reader.addEventListener("error", () => reject(new ApiError(400, { code: "file_gone", detail: "This file can no longer be read. Choose it again." })));
  reader.readAsDataURL(file);
});

export type Kind = NonNullable<Schemas["ImportInput"]["kind"]>;
/** `kind`: what it is, if somebody said so. */
export type Source = ({ file: File } | { text: string }) & { kind: Kind | null };

/** `into`: the collection that is open; another one can be chosen before saving. null: the import has to ask. */
export function useCreate(into: string | null | undefined, onDone: (id: string) => void) {
  return useChange({
    send: async (source: Source, once) => {
      const options = { kind: source.kind, ...(into !== undefined && { options: { collection: into } }) };
      const body = "text" in source ? { text: source.text, filename: "", ...options } : { filename: source.file.name, content_base64: await base64(source.file), ...options };
      return told(take(api.POST("/api/v1/imports", { body, headers: once })));
    },
    refreshes: ["imports"],
    apply: (client, draft) => {
      client.setQueryData(draftKey(draft.id), draft);
      void client.invalidateQueries({ queryKey: listQuery.queryKey });
    },
    onSaved: (draft) => draft && onDone(draft.id),
  });
}

/**
 * The change of one draft: of its options, of one row, of every row a filter shows, or a row that is added by hand or taken back. A form names the `revision` its
 * values are from. A single choice needs none: it holds nothing that could be old.
 */
export type Step = ({ draft: DraftChange } | { row: number; change: RowChange } | { filter: RowFilter; change: RowChange } | { add: RowNew } | { remove: number }) & { revision?: number };

/** Changes from everywhere on the page, one after the other: each is made to what the one before left. */
const queues = new Map<string, Promise<unknown>>();
/** Sent again, a change names the revision it named the first time; otherwise the server takes it for another one. */
const named = new Map<string, number | undefined>();
/** Which revision a change of this page made out of which. A form that shows the one before is not behind another device. */
const made = new Map<string, number>();
function revisionFor(id: string, seen: number): number {
  let revision = seen;
  for (let next = made.get(`${id}/${revision}`); next !== undefined; next = made.get(`${id}/${revision}`)) revision = next;
  return revision;
}

async function changeDraft(client: QueryClient, id: string, step: Step, once: Once): Promise<Draft> {
  const key = once["Idempotency-Key"];
  if (!named.has(key)) named.set(key, step.revision === undefined ? client.getQueryData<Draft>(draftKey(id))?.revision : revisionFor(id, step.revision));
  const from = named.get(key);
  const query = { revision: from ?? null };
  const path = { import_id: id };
  const draft = "draft" in step
    ? await take(api.PATCH("/api/v1/imports/{import_id}", { params: { path, query }, body: step.draft, headers: once }))
    : "row" in step
      ? (await take(api.PATCH("/api/v1/imports/{import_id}/rows/{row_id}", { params: { path: { ...path, row_id: step.row }, query }, body: { reset: false, for_equal: false, ...step.change }, headers: once }))).draft
      : "add" in step ? (await take(api.POST("/api/v1/imports/{import_id}/rows", { params: { path, query }, body: step.add, headers: once }))).draft
        : "remove" in step ? await take(api.DELETE("/api/v1/imports/{import_id}/rows/{row_id}", { params: { path: { ...path, row_id: step.remove }, query }, headers: once }))
          : await take(api.POST("/api/v1/imports/{import_id}/rows/batch", { params: { path, query }, body: { filter: step.filter, change: { reset: false, for_equal: false, ...step.change } }, headers: once }));
  if (from !== undefined && draft.revision > from) made.set(`${id}/${from}`, draft.revision);
  client.setQueryData<Draft>(draftKey(id), (old) => (old && old.revision > draft.revision ? old : draft));
  return draft;
}

const draftChangeKey = (id: string) => ["import-draft-change", id] as const;
/** Whether a change of this draft is on its way, from anywhere on the page. */
export const useDraftChanging = (id: string) => useIsMutating({ mutationKey: draftChangeKey(id) }) > 0;

export function useDraftChange(id: string, onDone?: (draft: Draft | undefined) => void, onNotSaved?: () => void) {
  const client = useQueryClient();
  return useChange({
    send: (step: Step, once) => {
      const turn = (queues.get(id) ?? Promise.resolve()).then(() => told(changeDraft(client, id, step, once)));
      queues.set(id, turn.catch(() => undefined));
      return turn;
    },
    key: draftChangeKey(id),
    refreshes: ["imports"],
    onSaved: (draft) => onDone?.(draft),
    onNotSaved: () => onNotSaved?.(),
  });
}

/** What the page showed when somebody pressed Import: exactly that is saved, or nothing. */
export type Shown = Pick<Draft, "revision" | "base">;

const EVERYTHING = ["imports", "collections", "purchases", "sealed"] as const;

export function useSaveImport(id: string, onDone: (left: number) => void) {
  const client = useQueryClient();
  return useChange({
    send: ({ revision, base }: Shown, once) =>
      told(take(api.POST("/api/v1/imports/{import_id}/commit", { params: { path: { import_id: id } }, body: { revision, base, unresolved: "keep" }, headers: once }))),
    refreshes: EVERYTHING,
    onSaved: (saved) => {
      if (saved) {
        // The button is gone; keyboard and screen reader go on at the top. The live updates may have shown the end already.
        if (client.getQueryData<Draft>(draftKey(id))?.state === "committed") {
          if (document.activeElement?.matches("body, #content")) document.querySelector<HTMLElement>("#content h1")?.focus({ preventScroll: true });
        } else if (saved.draft.state === "committed") focusNextPage();
        client.setQueryData(draftKey(id), saved.draft);
        sayDone(client, savedWords(saved.summary, saved.draft.options.mode), { undo_id: saved.operation_id });
      } else say("Import saved");
      onDone(saved?.summary.open_rows ?? 0);
    },
  });
}

/** The order is recorded already: only what this document newly says about its way. */
export function useAddDates(id: string) {
  const client = useQueryClient();
  return useChange({
    send: ({ revision, base }: Shown, once) => told(take(api.POST("/api/v1/imports/{import_id}/dates", { params: { path: { import_id: id } }, body: { revision, base }, headers: once }))),
    refreshes: EVERYTHING,
    onSaved: (saved) => {
      focusNextPage();
      if (saved) client.setQueryData(draftKey(id), saved.draft);
      sayDone(client, "Added to the order", { undo_id: saved?.operation_id ?? null });
    },
  });
}

/** The save that a press on Undo was about. Sent again, it is still that one, also if another part was saved meanwhile. */
const undoing = new Map<string, string>();
const CHANGED = "This import was changed somewhere else. Look at it again.";

export function useUndoImport() {
  const client = useQueryClient();
  const change = useChange({
    // `operation`: known on the page of an import. A list asks for it, and only if the import is still as it was shown.
    send: async ({ id, revision, operation }: Pick<Head, "id" | "revision"> & { operation?: string | null }, once) => {
      const key = once["Idempotency-Key"];
      if (!undoing.has(key)) {
        const known = operation ? undefined : await told(take(api.GET("/api/v1/imports/{import_id}", { params: { path: { import_id: id } } })));
        const latest = operation ?? known?.operation_id;
        if (!latest || (known && known.revision !== revision)) throw new ApiError(409, { code: "revision_changed", detail: CHANGED });
        undoing.set(key, latest);
      }
      const undo = () => told(take(api.POST("/api/v1/undo", { body: { operation_id: undoing.get(key)! }, headers: once })));
      // The page changes as soon as it hears of the undo, and its button is gone. So a lost answer is asked for once more here.
      return undo().catch((error: unknown) => {
        if (error instanceof ConnectionError) return undo();
        throw error;
      });
    },
    refreshes: EVERYTHING,
    onSaved: (done, { id, operation }) => {
      if (operation) focusNextPage();
      if (done) say(`Undone: ${done.summary}`);
      else say("This is undone already.");
      done?.warnings?.forEach((text) => say(text, { bad: true }));
      void client.invalidateQueries({ queryKey: ["imports", id] });
    },
  });
  const { problem } = change;
  return { ...change, problem: problem && { ...problem, text: problem.text.replace("Not saved", "Not undone") } };
}

export function useDiscard(onDone: () => void) {
  return useChange({
    send: async ({ id }: { id: string }) => {
      try {
        await told(take(api.DELETE("/api/v1/imports/{import_id}", { params: { path: { import_id: id } } })));
      } catch (error) {
        if (!(error instanceof ApiError) || error.status !== 404) throw error; // gone already
      }
    },
    refreshes: ["imports"],
    onSaved: onDone,
  });
}

export function useNewCollection(onDone: (file: string) => void) {
  return useChange({
    send: async ({ name }: { name: string }, once) => {
      await take(api.POST("/api/v1/collections", { body: { name }, headers: once }));
      const { collections } = await take(api.GET("/api/v1/collections")); // the server may write the name of the file differently
      return collections.find((file) => collectionName(file).toLowerCase() === name.toLowerCase());
    },
    refreshes: ["collections"],
    onSaved: (file) => file && onDone(file),
  });
}

/** Rows that are still open, with the reason, as a file: to put them right there and import them again. */
export async function saveOpenLines(id: string): Promise<void> {
  const { filename, text } = await take(api.GET("/api/v1/imports/{import_id}/open-rows", { params: { path: { import_id: id } } }));
  const table = filename.endsWith(".csv");
  const address = URL.createObjectURL(new Blob([table ? "\uFEFF" : "", text], { type: table ? "text/csv" : "text/plain" })); // the mark tells a spreadsheet how to read umlauts
  const link = document.createElement("a");
  link.href = address;
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(address), 10_000);
}
