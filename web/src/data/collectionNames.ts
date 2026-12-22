import type { QueryClient } from "@tanstack/react-query";

import { collectionName, collectionsQuery } from "./openCollection";
import { preferencesQuery } from "./preferences";
import { fileRenamed, nameNow } from "./undo";

/** Whether two names are the same file: capitals make no difference on Windows and macOS. */
const alike = (name: string) => name.normalize("NFC").toLowerCase();

/** What is wrong with a name for a collection. `self`: the file that gets it, which may keep it with other capitals. */
export function nameProblem(text: string, files: readonly string[], self?: string): string | undefined {
  const name = text.trim();
  if (name === "") return "Enter a name";
  if (/[/\\]|\.\./.test(name)) return "Use a name without / \\ and ..";
  if (/^\.|\.(json|ya?ml)$/i.test(name)) return "Use a name without a dot at the start and without .json at the end";
  if (new TextEncoder().encode(name).length > 200) return "Use a shorter name";
  const other = files.find((file) => file !== self && alike(collectionName(file)) === alike(name));
  return other && (collectionName(other) === name ? "There is a collection with this name" : `There is already ${collectionName(other)}. Capitals make no difference.`);
}

/** What a file is called after every rename that this page knows of. */
export const fileNow = (file: string): string => nameNow(`${file}#`).slice(0, -1);

/** Puts a new list of collections in place at once, so that no page opens another one until it is loaded. */
export function setCollections(client: QueryClient, change: (files: string[]) => string[]): void {
  client.setQueryData(collectionsQuery.queryKey, (files) => files && change(files));
}

/** After a rename from this page. Whoever has it open goes on under the new name. */
export function collectionRenamed(client: QueryClient, from: string, to: string): void {
  fileRenamed(from, to);
  setCollections(client, (files) => [...files.filter((file) => file !== from && file !== to), to]);
  client.setQueryData(preferencesQuery.queryKey, (old) => (old?.collection === from ? { ...old, collection: to } : old));
}
