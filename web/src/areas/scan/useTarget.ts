import { useQuery } from "@tanstack/react-query";

import { useLibrary } from "../../data/catalog";
import type { Library } from "../../data/library";
import { collectionName, useOpenCollection } from "../../data/openCollection";
import { fileNow } from "../../data/renames";
import { sessionQuery } from "../../data/scan";

export interface Target {
  /** Where the cards go. undefined: not known yet, or `gone`; null: there is no collection. */
  file: string | null | undefined;
  name: string;
  /** The one they were to go to, if it was deleted. No other one is taken for it: somebody has to choose. */
  gone: string | undefined;
  /** Somebody has to choose one, because it is `gone` or nobody ever chose any. */
  asks: boolean;
  files: string[] | undefined;
  /** The catalog with this collection; undefined while it loads. */
  library: Library | undefined;
  /** Nothing of it is on its way any more; what failed counts too. */
  arrived: boolean;
}

/** Where the cards go. The server says it, because it saves those of an opened product by itself. */
export function useTarget(): Target {
  const { data: session } = useQuery(sessionQuery);
  const { files, error: noFiles } = useOpenCollection();
  const said = session?.target.collection;
  const wanted = said && (files?.includes(said) ? said : fileNow(said)); // it may have a new name since
  const isGone = wanted && files && !files.includes(wanted); // the session comes a moment after the list
  const gone = files?.length === 0 ? undefined : isGone ? wanted : (session?.target.gone ?? undefined);
  const file = files?.length === 0 ? null : gone ? undefined : wanted;
  const asks = gone !== undefined || (session !== undefined && !said && (files?.length ?? 0) > 0);
  const { library, error } = useLibrary(file ?? undefined);
  const arrived = session !== undefined && (files !== undefined || noFiles !== null) && (library !== undefined || error !== null);
  return { file, name: file ? collectionName(file) : "", gone, asks, files, library, arrived };
}
