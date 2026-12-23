import type { components } from "../api/schema";
import { fileNow } from "./renames";

/** What the server remembers about it, see `src/services/preferences.py`. */
export type Chosen = Partial<Pick<components["schemas"]["Preferences"], "collection" | "former_collections" | "replaced_collection">>;

const nameOf = (file: string) => file.replace(/\.(json|ya?ml)$/i, "").toLowerCase();
const before = (one: string, other: string) => (one < other ? -1 : one > other ? 1 : 0);
/** As the server sorts them. */
export const byName = (one: string, other: string): number => before(nameOf(one), nameOf(other)) || before(one, other);

function find(file: string | null | undefined, files: readonly string[]): string | undefined {
  if (!file) return undefined;
  return files.includes(file) ? file : files.find((one) => one === fileNow(file));
}

/**
 * Which file is open: the one chosen last. If it is gone, the last one that was open before it, and without one the first
 * by name, so that every device opens the same. `shown`: what this page shows; as long as nobody has chosen, it stays
 * when another one comes before it. `null`: there is none.
 */
export function openFile(chosen: Chosen | undefined, files: readonly string[] | undefined, shown?: string): string | null | undefined {
  if (!files) return chosen?.collection ?? undefined; // most likely it is there, so its cards can load already
  const candidates = chosen?.collection ? [chosen.collection, ...(chosen.former_collections ?? [])] : [shown, ...(chosen?.former_collections ?? [])];
  for (const one of candidates) {
    const there = find(one, files);
    if (there) return there;
  }
  return files.toSorted(byName)[0] ?? null;
}

/** What this page shows, what was chosen on it but is not in its list yet, and which one it left only because that one
 * seemed to be gone. */
export const page: { shown?: string | null; chosen?: string; left?: Left | undefined } = {};

/** `message`: which says so. `window`: what was open then; a form opened since is about `next`. */
export interface Left {
  gone: string;
  next: string | null;
  message?: number;
  window?: Element | null;
}

/** Somebody goes on in the one that is shown instead, as the message says: from now on the page stays with it. */
export const stay = (): void => void (page.left = undefined);

/** The one that seemed to be gone has a new name: the page goes back to it, unless somebody has chosen another one or
 * went on in the one shown since. The answer is what it had left. */
export function backTo(from: string, to: string, window: Element | null = null): Left | undefined {
  const { left } = page;
  if (left?.gone !== from) return undefined;
  stay();
  if (page.shown !== left.next || page.chosen || (window && window !== left.window)) return undefined;
  page.shown = to;
  return left;
}

/**
 * Which one is open on this page. It stays with its collection until somebody chooses another one here, or it is gone: a
 * choice made on another device must not put another collection under what is being done here. A page that is loaded
 * opens the last choice of all devices.
 */
export function openHere(chosen: Chosen | undefined, files: readonly string[] | undefined, last?: string): string | null | undefined {
  if (!files) return page.chosen ?? page.shown ?? openFile(chosen, files, last);
  return find(page.chosen, files) ?? find(page.shown, files) ?? openFile(chosen, files, last);
}

/** The one that is gone, as long as another one is open instead of it without anybody having chosen that. */
export function replacedBy(chosen: Chosen | undefined, files: readonly string[] | undefined): string | undefined {
  if (files && chosen?.collection && !find(chosen.collection, files)) return chosen.collection;
  return chosen?.replaced_collection ?? undefined;
}

/** What is remembered after a choice. The server comes to the same. */
export function choosing(old: Chosen, collection: string, files: readonly string[] | undefined): Chosen {
  const was = openFile(old, files);
  const former = [...new Set([was, ...(old.former_collections ?? [])])].filter((one) => typeof one === "string" && one !== collection) as string[];
  return { collection, former_collections: former.slice(0, 20), replaced_collection: null };
}

/** Made by "Try it with sample cards", and not renamed: `Sample Collection.json`, `Sample Collection (2).json`. */
export const isSample = (file: string): boolean => /^Sample Collection( \(\d+\))?\.json$/.test(file);

/** What is remembered after this one was deleted. After a sample with one other left it is clear where new cards go. */
export function without(old: Chosen, gone: string, files: readonly string[], shown?: string): Chosen {
  if (openFile(old, files, shown) !== gone) return {};
  const left = files.filter((file) => file !== gone);
  const now = openFile({ former_collections: old.former_collections ?? null }, left) ?? null;
  return { collection: now, former_collections: (old.former_collections ?? []).filter((one) => one !== now), replaced_collection: isSample(gone) && left.length === 1 ? null : gone };
}
