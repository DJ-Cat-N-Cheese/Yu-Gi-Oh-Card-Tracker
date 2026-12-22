import { useQueryClient } from "@tanstack/react-query";

import { api, take } from "../../api/client";
import { takeChange, useCollectionChange } from "../../data/collectionChange";
import { sayDone } from "../../data/undo";

/** Removes a storage; `to`: where its cards go, null leaves them without one. */
export function useDeleteStorage(onDone: () => void) {
  const client = useQueryClient();
  return useCollectionChange<{ file: string; name: string; to: string | null }>({
    send: ({ file, name, to }, once) =>
      takeChange(take(api.DELETE("/api/v1/collections/{filename}/storage/{name}", { params: { path: { filename: file, name }, query: { response: "summary", ...(to !== null && { remap_to: to }) } }, headers: once }))),
    onSaved: (saved, { name }) => {
      sayDone(client, `Deleted ${name}`, saved);
      onDone();
    },
  });
}
