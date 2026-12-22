import type { QueryClient } from "@tanstack/react-query";

import { collectionName, collectionsQuery } from "./openCollection";
import { preferencesQuery } from "./preferences";
import { fileRenamed, nameNow } from "./undo";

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
