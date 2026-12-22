import { useEffect } from "react";
import { useSearchParams } from "react-router";

import { BEST_KNOWN } from "../../data/copies";
import { useGoneStorage } from "../../data/goneStorage";
import type { Library } from "../../data/library";
import { usePreferences, useRememberChoice } from "../../data/preferences";
import { say } from "../../ui/say";
import type { NewCopies } from "./copies";

/**
 * What new copies are: as chosen last, on every device. They stand above the cards in words. `?storage=` in the address, from the page of a storage, goes before the last choice.
 */
export function useNewCopies(library: Library | undefined): [NewCopies, (next: NewCopies) => void] {
  const [params, setParams] = useSearchParams();
  const last = usePreferences()?.new_copies;
  const remember = useRememberChoice();
  const place = params.get("storage") ?? last?.storage ?? null;
  const gone = useGoneStorage(library?.collection?.file, library?.collection?.storages, place);
  useEffect(() => {
    if (gone) say(`'${gone}' was deleted. New copies now go to no storage.`, { bad: true });
  }, [gone]);
  // A storage of another collection, or one that is gone, is none.
  const isKnown = library?.collection?.storages.some(({ name }) => name === place) ?? false;
  const copies: NewCopies = { language: last?.language ?? "EN", condition: last?.condition ?? BEST_KNOWN, firstEdition: last?.first_edition ?? false, storage: isKnown ? place : null };
  const choose = (next: NewCopies) => {
    remember({ new_copies: { language: next.language, condition: next.condition, first_edition: next.firstEdition, storage: next.storage } });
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
