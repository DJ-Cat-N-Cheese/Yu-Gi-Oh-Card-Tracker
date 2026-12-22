import { useQuery } from "@tanstack/react-query";

import { useLibrary } from "../../data/catalog";
import type { Library } from "../../data/library";
import { collectionName, useOpenCollection } from "../../data/openCollection";
import { sessionQuery } from "../../data/scan";

export interface Target {
  /** Where the cards go. undefined: not known yet, or `gone`; null: there is no collection. */
  file: string | null | undefined;
  name: string;
  /** The one they were to go to, if it was deleted. No other one is taken for it: somebody has to choose. */
  gone: string | undefined;
  files: string[] | undefined;
  /** The catalog with this collection; undefined while it loads. */
  library: Library | undefined;
}

/** The collection chosen for this session, otherwise the one that is open. */
export function useTarget(): Target {
  const { data: session } = useQuery(sessionQuery);
  const open = useOpenCollection();
  const chosen = session?.settings.collection;
  const gone = !open.files || open.files.length === 0 ? undefined : chosen ? (open.files.includes(chosen) ? undefined : chosen) : session && open.replaced;
  const file = gone ? undefined : open.files?.length === 0 ? null : (chosen ?? (session && open.file));
  const { library } = useLibrary(file ?? undefined);
  return { file, name: file ? collectionName(file) : "", gone, files: open.files, library };
}
