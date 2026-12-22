import { keepPreviousData, type QueryClient, queryOptions } from "@tanstack/react-query";

import { api, take } from "../../api/client";
import { ApiError } from "../../api/errors";
import type { components } from "../../api/schema";
import { forgetUndo, setLastUndo } from "../../data/lastUndo";
import { dayNumber, shortDate, today } from "../../data/money";
import { refresh } from "../../data/refresh";
import { Tries } from "../../data/tries";
import { sayTakenBack } from "../../data/undo";
import { say } from "../../ui/say";
import type { Cards } from "./deck";
import { type DeckItem, NO_FOLDER } from "./deckList";

type Schemas = components["schemas"];
export type Deck = Schemas["DeckPage"];
export type Summary = Schemas["DeckSummary"];
export type BanListInfo = Schemas["BanListInfo"];

/** What the server calls "in no storage". */
export const NO_STORAGE = "__UNASSIGNED__";

/** What the server calls all collections together. */
export const ALL_COLLECTIONS = "*";

/** Where owned copies are counted. Without a file nothing is counted. */
export interface CountFrom {
  collection: string | undefined;
  storage: string | undefined;
}

export interface Place {
  folder: string;
  filename: string;
}

export const deckName = (filename: string): string => filename.replace(/\.ydk$/i, "");
export const folderName = (folder: string): string => (folder === NO_FOLDER ? "No folder" : folder);

/** `/decks/Tournament/2026/Blue-Eyes` */
export function deckAddress({ folder, filename }: Place): string {
  return ["/decks", ...(folder === NO_FOLDER ? [] : folder.split("/")).map(encodeURIComponent), encodeURIComponent(deckName(filename))].join("/");
}
/** `Tournament/2026/Blue-Eyes.ydk`, without the folder if it lies in none. */
export const deckId = ({ folder, filename }: Place): string => (folder === NO_FOLDER ? filename : `${folder}/${filename}`);
export const playAddress = (place: Place): string => `/playtest?deck=${encodeURIComponent(deckId(place))}`;
export function placeOf(path: string): Place {
  const parts = path.split("/").filter(Boolean);
  const name = parts.pop() ?? "";
  return { folder: parts.join("/") || NO_FOLDER, filename: /\.ydk$/i.test(name) ? name : `${name}.ydk` };
}

/**
 * Where a deck or folder was before it got another name on this device. After an Undo it is there again, after a Redo
 * it is back under the new one. A way leads on only from where it was really seen, as it may be gone altogether.
 */
class OtherNames<Name> {
  private readonly others = new Map<string, Name>();
  private readonly wasThere = new Set<string>();
  private readonly keyOf: (name: Name) => string;
  constructor(keyOf: (name: Name) => string) {
    this.keyOf = keyOf;
  }
  readonly remember = (from: Name, to: Name): void => {
    if (this.keyOf(from) === this.keyOf(to)) return;
    this.others.set(this.keyOf(to), from);
    this.others.set(this.keyOf(from), to);
    this.seen(to);
  };
  readonly seen = (name: Name): void => void this.wasThere.add(this.keyOf(name));
  /** `name` is not there any more. */
  readonly insteadOf = (name: Name): Name | undefined => (this.wasThere.delete(this.keyOf(name)) ? this.others.get(this.keyOf(name)) : undefined);
}
export const otherPlaces = new OtherNames<Place>(deckAddress);
export const otherFolders = new OtherNames<string>((path) => path);

export const decksQuery = (count: CountFrom, banlist: string | undefined) =>
  queryOptions({
    queryKey: ["decks", "list", count, banlist ?? ""],
    queryFn: ({ signal }) =>
      take(api.GET("/api/v1/decks", { params: { query: { summary: true, ...given(count), ...(banlist && { banlist }) } }, signal })) as Promise<DeckItem[]>,
    placeholderData: keepPreviousData,
  });

export const foldersQuery = queryOptions({
  queryKey: ["decks", "folders"],
  queryFn: ({ signal }) => take(api.GET("/api/v1/decks/tree", { signal })),
});

export const deckKey = ({ folder, filename }: Place) => ["decks", "deck", folder, filename] as const;
export const deckQuery = (place: Place) =>
  queryOptions({
    queryKey: deckKey(place),
    queryFn: ({ signal }) => take(api.GET("/api/v1/decks/{filename}", { params: { path: { filename: place.filename }, query: { folder: place.folder } }, signal })),
  });

/** Counted by the server for exactly these cards, saved or not. The last answer stays until the next one is there. */
export const summaryQuery = (cards: Cards, count: CountFrom, banlist: string | undefined, cover: number | null) =>
  queryOptions({
    queryKey: ["decks", "summary", cards, count, banlist ?? "", cover],
    queryFn: ({ signal }) =>
      take(api.POST("/api/v1/decks/summary", {
        body: { main: [...cards.main], extra: [...cards.extra], side: [...cards.side], ...given(count), ...(banlist && { banlist }), cover_card_id: cover },
        signal,
      })),
    placeholderData: keepPreviousData,
  });

export const suggestionsQuery = ({ folder, filename }: Place) =>
  queryOptions({
    queryKey: ["decks", "suggestions", folder, filename],
    queryFn: ({ signal }) => take(api.GET("/api/v1/decks/{filename}/suggestions", { params: { path: { filename }, query: { folder } }, signal })),
  });
export const proposalsQuery = queryOptions({
  queryKey: ["decks", "proposals"],
  queryFn: ({ signal }) => take(api.GET("/api/v1/deck-proposals", { signal })),
});

/** What a file or a link would bring, before anything is saved. */
export const importPreviewQuery = (source: DeckSource, folder: string) =>
  queryOptions({
    queryKey: ["decks", "import-preview", source, folder],
    queryFn: ({ signal }) =>
      take(api.POST("/api/v1/decks/import", { params: { query: { preview: true } }, body: { ...source, folder, keep_both: false, overwrite: false }, signal })) as Promise<Schemas["DeckImportPreview"]>,
    gcTime: 0,
  });
export type DeckSource = { ydk: string; name: string } | { url: string };

export const pullListQuery = ({ folder, filename }: Place, collection: string) =>
  queryOptions({
    queryKey: ["decks", "pull-list", folder, filename, collection],
    queryFn: ({ signal }) => take(api.GET("/api/v1/decks/{filename}/pull-list", { params: { path: { filename }, query: { folder, collection } }, signal })),
  });

export const banListsQuery = queryOptions({
  queryKey: ["decks", "ban-lists"],
  queryFn: ({ signal }) => take(api.GET("/api/v1/banlists", { params: { query: { details: true } }, signal })) as Promise<BanListInfo[]>,
});
export const banListQuery = (name: string) =>
  queryOptions({
    queryKey: ["decks", "ban-list", name],
    queryFn: ({ signal }) => take(api.GET("/api/v1/banlists/{name}", { params: { path: { name } }, signal })),
  });

const given = ({ collection, storage }: CountFrom) => ({ ...(collection && { collection }), ...(collection && storage && { storage }) });

/** `today`, `19 Dec` */
export function changedDay(seconds: number): string {
  const date = new Date(seconds * 1000);
  const day = `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
  const ago = dayNumber(today()) - dayNumber(day);
  return ago === 0 ? "today" : ago === 1 ? "yesterday" : shortDate(day) + (day.slice(0, 4) === today().slice(0, 4) ? "" : ` ${day.slice(0, 4)}`);
}

export const decksCounted = (number: number): string => `${number.toLocaleString("en-US")} ${number === 1 ? "deck" : "decks"}`;
export const cardsCounted = (number: number): string => `${number.toLocaleString("en-US")} ${number === 1 ? "card" : "cards"}`;

/**
 * Changes the loaded lists of decks at once; the server's own list follows. It can be slow, and it starts again with
 * every change made elsewhere, so nobody should have to wait for it to see what was just done.
 */
async function changeLists(client: QueryClient, change: (decks: DeckItem[], key: string) => DeckItem[]): Promise<void> {
  const lists = { queryKey: ["decks", "list"] as const };
  await client.cancelQueries(lists); // also puts back what was there before, so first
  for (const [key, decks] of client.getQueriesData<DeckItem[]>(lists)) if (decks) client.setQueryData(key, change(decks, JSON.stringify(key)));
  await refresh(client, ["decks"]);
}

/** The decks as they were in each loaded list. */
export type Listed = Map<string, Map<string, DeckItem>>;
/**
 * Notes the loaded lists, for `sayDeleted`. Before the deletion is sent: a list that is loaded before its answer comes
 * lacks the decks already.
 */
export function noteLists(client: QueryClient, listed: Listed): void {
  for (const [key, decks] of client.getQueriesData<DeckItem[]>({ queryKey: ["decks", "list"] })) {
    const name = JSON.stringify(key);
    const known = listed.get(name) ?? new Map<string, DeckItem>();
    for (const deck of decks ?? []) known.set(`${deck.folder}/${deck.filename}`, deck);
    listed.set(name, known);
  }
}

/**
 * Says that decks were deleted, takes them out of the lists and offers to bring them back, also after the page was left.
 * `isGone` names them, `listed` is what Undo shows at once.
 */
export function sayDeleted(client: QueryClient, text: string, isGone: (deck: Place) => boolean, undoId: string | null | undefined, listed: Listed): void {
  void changeLists(client, (decks) => decks.filter((deck) => !isGone(deck)));
  if (!undoId) {
    say(text);
    return;
  }
  const tries = new Tries<string>();
  let running = false;
  const isUndone = (back?: string) => {
    sayTakenBack(client, text, back, () => sayDeleted(client, text, isGone, undoId, listed));
    void changeLists(client, (decks, key) => {
      const there = new Set(decks.map((deck) => `${deck.folder}/${deck.filename}`));
      return [...decks, ...[...(listed.get(key)?.values() ?? [])].filter((deck) => isGone(deck) && !there.has(`${deck.folder}/${deck.filename}`))];
    });
  };
  const undo = async () => {
    if (running) return;
    running = true;
    forgetUndo(run);
    const attempt = tries.attempt(undoId, undefined);
    try {
      const done = await take(api.POST("/api/v1/undo", { body: { operation_id: undoId }, headers: { "Idempotency-Key": attempt.key } }));
      isUndone(done?.operation_id ?? undefined);
      return;
    } catch (error) {
      const code = error instanceof ApiError ? error.code : undefined;
      if (code === "already_done" || code === "already_undone") return isUndone();
      if (code === "conflict") say(`Cannot be undone: ${(error as ApiError).message}`, { bad: true });
      else say(tries.failed(attempt, error).text.replace("Not saved", "Not undone"), { bad: true, action: { label: "Try again", run } });
    } finally {
      running = false;
    }
    void refresh(client, ["decks"]);
  };
  const run = () => void undo();
  setLastUndo(run);
  say(text, { undo: run });
}

/** For `sayDeleted`: exactly these decks. */
export const oneOf = (places: readonly Place[]) => (deck: Place): boolean => places.some(({ folder, filename }) => folder === deck.folder && filename === deck.filename);
