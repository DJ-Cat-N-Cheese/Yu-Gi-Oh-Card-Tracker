import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useEffectEvent } from "react";
import { useSearchParams } from "react-router";

import { BEST_KNOWN } from "../../data/copies";
import { isChoiceLost, useChosenStorage } from "../../data/chosenStorage";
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
  const { storage, gone } = useChosenStorage(library?.collection?.file, library?.collection?.storages, place); // one of another collection is none
  const client = useQueryClient();
  const isInAddress = params.has("storage"); // then it is only chosen here, and nothing follows
  useEffect(() => {
    if (!gone) return;
    let isLeft = false;
    void (async () => {
      if ((isInAddress || (await isChoiceLost(client, gone))) && !isLeft) say(`'${gone}' was deleted. New copies now go to no storage.`, { bad: true });
    })();
    return () => {
      isLeft = true;
    };
  }, [client, gone, isInAddress]);
  const setAddress = (name: string | null) => setParams((before) => {
    const address = new URLSearchParams(before);
    if (name) address.set("storage", name);
    else address.delete("storage");
    return address;
  }, { replace: true, preventScrollReset: true });
  const nameAddress = useEffectEvent(setAddress);
  const renamed = params.has("storage") && storage !== place ? storage : null;
  useEffect(() => {
    if (renamed) nameAddress(renamed); // whoever comes back to this page still finds it
  }, [renamed]);
  const copies: NewCopies = { language: last?.language ?? "EN", condition: last?.condition ?? BEST_KNOWN, firstEdition: last?.first_edition ?? false, storage };
  const choose = (next: NewCopies) => {
    remember({ new_copies: { language: next.language, condition: next.condition, first_edition: next.firstEdition, storage: next.storage } });
    if (params.has("storage")) setAddress(null);
  };
  return [copies, choose];
}
