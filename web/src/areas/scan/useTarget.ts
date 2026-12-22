import { useQuery } from "@tanstack/react-query";

import { useLibrary } from "../../data/catalog";
import type { Library } from "../../data/library";
import { collectionName, useOpenCollection } from "../../data/openCollection";
import { sessionQuery } from "../../data/scan";

export interface Target {
  /** Where the cards go. undefined: not known yet; null: there is no collection. */
  file: string | null | undefined;
  name: string;
  files: string[] | undefined;
  /** The catalog with this collection; undefined while it loads. */
  library: Library | undefined;
}

/** The collection chosen for this session, otherwise the one that is open. */
export function useTarget(): Target {
  const { data: session } = useQuery(sessionQuery);
  const open = useOpenCollection();
  const chosen = session?.settings.collection;
  const file = chosen && (!open.files || open.files.includes(chosen)) ? chosen : session && open.file;
  const { library } = useLibrary(file ?? undefined);
  return { file, name: file ? collectionName(file) : "", files: open.files, library };
}
