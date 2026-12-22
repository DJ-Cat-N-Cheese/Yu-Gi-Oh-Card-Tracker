import { useState } from "react";
import { useSearchParams } from "react-router";

import { BEST_KNOWN } from "../../data/copies";
import type { Library } from "../../data/library";
import { usePreferences, useRememberChoice } from "../../data/preferences";
import type { NewCopies } from "./copies";

/**
 * What new copies are: as chosen last, on every device. "1st edition" is worth money and easily overlooked, so it only
 * holds until the page is left. `?storage=` in the address, from the page of a storage, goes before the last choice.
 */
export function useNewCopies(library: Library | undefined): [NewCopies, (next: NewCopies) => void] {
  const [params, setParams] = useSearchParams();
  const last = usePreferences()?.new_copies;
  const remember = useRememberChoice();
  const [firstEdition, setFirstEdition] = useState(false);
  const place = params.get("storage") ?? last?.storage ?? null;
  // A storage of another collection, or one that is gone, is none.
  const isKnown = library?.collection?.storages.some(({ name }) => name === place) ?? false;
  const copies: NewCopies = { language: last?.language ?? "EN", condition: last?.condition ?? BEST_KNOWN, firstEdition, storage: isKnown ? place : null };
  const choose = (next: NewCopies) => {
    setFirstEdition(next.firstEdition);
    remember({ new_copies: { language: next.language, condition: next.condition, storage: next.storage } });
    if (params.has("storage")) {
      setParams((before) => {
        const address = new URLSearchParams(before);
        address.delete("storage");
        return address;
      }, { replace: true, preventScrollReset: true });
    }
  };
  return [copies, choose];
}
