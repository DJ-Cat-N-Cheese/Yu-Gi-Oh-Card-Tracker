import type { QueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { preferencesQuery } from "./preferences";
import { reload } from "./refresh";

/**
 * What became of `name` when the storages of its collection changed: null if it was deleted. A renamed one keeps its
 * place among the others. The server goes by the same rule: `storages_renamed` in `src/core/persistence.py`.
 */
export function storageAfter(name: string, before: readonly string[], after: readonly string[]): string | null {
  if (after.includes(name)) return name;
  const gone = before.filter((one) => !after.includes(one));
  const made = after.filter((one) => !before.includes(one));
  return gone.length === 1 && made.length === 1 && gone[0] === name && before.indexOf(name) === after.indexOf(made[0]!) ? made[0]! : null;
}

interface Known {
  file: string;
  chosen: string;
  names: readonly string[];
  now: string | null;
}

/**
 * The storage chosen for new copies, under the name it has now: it may be renamed or deleted here or on another device
 * while the page is open. `gone`: its name, if it was there on this page and was deleted. One that was never there belongs
 * to another collection, and says nothing. `storages`: undefined while they load.
 */
export function useChosenStorage(file: string | null | undefined, storages: readonly { name: string }[] | undefined, chosen: string | null): { storage: string | null; gone: string | undefined } {
  const [known, setKnown] = useState<Known>();
  const names = storages?.map(({ name }) => name);
  let now = known?.file === file && known?.chosen === chosen ? known : undefined;
  if (file && chosen && names) {
    if (!now && names.includes(chosen)) now = { file, chosen, names, now: chosen };
    else if (now && (now.names.length !== names.length || now.names.some((name, at) => name !== names[at]))) {
      now = { ...now, names, now: now.now === null ? (names.includes(chosen) ? chosen : null) : storageAfter(now.now, now.names, names) };
    }
    if (now && now !== known) setKnown(now);
  }
  return { storage: names ? (now?.now ?? null) : null, gone: names && now?.now === null ? now.chosen : undefined };
}

const FOLLOWED_MS = 1000;
/**
 * Whether new copies really have no storage after `name` was deleted. If its cards were moved to another one, the choice
 * follows them on the server, but the news of the collection comes first.
 */
export async function isChoiceLost(client: QueryClient, name: string): Promise<boolean> {
  await new Promise((resolve) => setTimeout(resolve, FOLLOWED_MS));
  await reload(client, { queryKey: preferencesQuery.queryKey });
  return client.getQueryData(preferencesQuery.queryKey)?.new_copies?.storage === name;
}
