import type { QueryClient } from "@tanstack/react-query";

import { collectionName, collectionsQuery, goBackTo, goneText, lastShown, openNow, told } from "./openCollection";
import { preferencesQuery } from "./preferences";
import { closeMessage, isOpen, say } from "../ui/say";
import { fileRenamed } from "./renames";
import { byName, without } from "./whichOpen";

/** What belongs to a collection and is loaded somewhere: it goes along with a new name, a deletion and its Undo. */
export const OF_A_COLLECTION = ["collections", "images", "purchases", "decks", "sealed", "imports"] as const;

/** Two names with the same result are one file on Windows and macOS: `Straße` and `STRASSE`, `Café` however the accent is stored. */
export const alike = (name: string) => name.normalize("NFC").toUpperCase().toLowerCase().normalize("NFC");

// oxlint-disable-next-line no-control-regex -- a pasted line break or tab
const NOT_ON_WINDOWS = /[<>:"|?*\u0000-\u001F\u007F]/;
const DEVICE = /^(con|prn|aux|nul|conin\$|conout\$|(com|lpt)[0-9¹²³])\s*(\..*)?$/i;

/** What is wrong with a name for a collection. `self`: the file that gets it, which may keep it with other capitals. */
export function nameProblem(text: string, files: readonly string[], self?: string): string | undefined {
  const name = text.trim();
  if (name === "") return "Enter a name";
  if (/[/\\]|\.\.|%2e|%2f|%5c|%00/i.test(name.normalize("NFKC"))) return "Use a name without / \\ and ..";
  if (/^\.|\.$|\.(json|ya?ml)$/i.test(name)) return "Use a name without a dot at the start or end and without .json";
  if (NOT_ON_WINDOWS.test(name)) return 'Use a name without < > : " | ? *';
  if (DEVICE.test(name)) return "Windows keeps this name for itself. Use another one";
  if (new TextEncoder().encode(name).length > 200) return "Use a shorter name";
  const other = files.find((file) => file !== self && alike(collectionName(file)) === alike(name));
  return other && (collectionName(other) === name ? "There is a collection with this name" : `There is already ${collectionName(other)}, which is the same name`);
}

/** `Binder 2`: like this name, and free. */
export function freeName(name: string, files: readonly string[]): string {
  const taken = new Set(files.map((file) => alike(collectionName(file))));
  let number = 2;
  while (taken.has(alike(`${name} ${number}`))) number++;
  return `${name} ${number}`;
}

/** Puts a new list of collections in place at once, so that no page opens another one until it is loaded. A list on
 * its way may be from before and would take this back: it is asked for again. */
export function setCollections(client: QueryClient, change: (files: string[]) => string[]): void {
  const { queryKey } = collectionsQuery;
  client.setQueryData(queryKey, (files) => files && change(files).toSorted(byName));
  // Cancelled first: of the very first load `invalidateQueries` would only wait for the answer that is on its way.
  if (client.isFetching({ queryKey, exact: true })) void client.cancelQueries({ queryKey, exact: true }).then(() => client.invalidateQueries({ queryKey, exact: true }));
}

/** The last message about a new name of the collection that one is in. */
let renamed: { from: string; to: string; message: number } | undefined;

/** After a rename, from here or elsewhere. Whoever has it open goes on under the new name. The list and the choice change
 * together: with only one of them new, another collection would be open for a moment. */
export function collectionRenamed(client: QueryClient, from: string, to: string): void {
  const now = (file: string) => (file === from ? to : file);
  fileRenamed(from, to);
  client.setQueryData(preferencesQuery.queryKey, (old) => old && {
    ...old, ...(old.collection && { collection: now(old.collection) }), ...(old.former_collections && { former_collections: old.former_collections.map(now) }),
  });
  setCollections(client, (files) => [...files.filter((file) => file !== from && file !== to), to]);
  // Renamed again while the message is still there and that one is open: it goes on from the name that was said to be gone.
  const earlier = renamed && renamed.to === from && isOpen(renamed.message) && openNow(client) === to ? renamed : undefined;
  const left = goBackTo(from, to);
  if (!left && !earlier) return;
  if (left?.message !== undefined) closeMessage(left.message);
  if (earlier) closeMessage(earlier.message);
  const first = earlier?.from ?? from;
  renamed = { from: first, to, message: say(`'${collectionName(first)}' was not deleted, it has a new name. You are in '${collectionName(to)}' again.`) };
}

/** Before a deletion is sent from this page: whether that one is open. What becomes of it is then said with the deletion. */
export function deletingHere(file: string): boolean {
  if (lastShown() !== file) return false;
  told.add(file);
  return true;
}

/** After it. The same one opens as on every other device; the answer is that one, or undefined if `wasOpen` is false.
 * `isBefore`: it was a merge that was undone, so going back is what was asked for, and new cards go there too. */
export function collectionDeleted(client: QueryClient, gone: string, wasOpen: boolean, isBefore = false): string | null | undefined {
  const files = client.getQueryData(collectionsQuery.queryKey) ?? [];
  client.setQueryData(preferencesQuery.queryKey, (old) => old && { ...old, ...without(old, gone, files, gone), ...(isBefore && { replaced_collection: null }) });
  setCollections(client, (known) => known.filter((file) => file !== gone));
  return wasOpen ? (openNow(client) ?? null) : undefined;
}

/** It was refused, or nobody knows. If another one is open already because of it, that has to be said now. */
export function deletionFailed(client: QueryClient, file: string, wasOpen: boolean): void {
  if (wasOpen && !told.delete(file) && lastShown() !== file) say(goneText(file, openNow(client)));
}
