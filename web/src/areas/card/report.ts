import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef } from "react";

import { note } from "../../api/report";
import { collectionKey } from "../../data/keys";

/** For the logs (#701): what the card page chose first and how old the collection was then, and a copy that turned up later. */
export function useCardReport(tab: "copies" | "printings" | "text", copies: number, file: string | undefined, all: boolean): void {
  const client = useQueryClient();
  const first = useRef<{ had: boolean; at: number; told: boolean }>(undefined);
  useEffect(() => {
    if (!first.current) {
      const loaded = file ? client.getQueryState(collectionKey(file))?.dataUpdatedAt : undefined;
      first.current = { had: copies > 0, at: Date.now(), told: false };
      note("card-open", { tab, copies: copies > 0 ? "some" : "none", all, ...(loaded && { age: Math.max(0, Math.round((Date.now() - loaded) / 1000)) }) });
      return;
    }
    const { had, at, told } = first.current;
    if (had || told || copies === 0) return;
    first.current.told = true;
    note("card-copies", { tab, ms: Date.now() - at });
  }, [all, client, copies, file, tab]);
}
