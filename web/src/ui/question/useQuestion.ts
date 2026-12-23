import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { type ScanSession, useEditionForAll } from "../../data/scan";
import { useArrived } from "../useArrived";
import type { Details } from "./answer";
import { detailsQuery, printingsQuery } from "./data";

export interface EditionForAll {
  /** Nothing is said for all yet, so the answer about this card is the first answer for the others. */
  open: boolean;
  /** A mixed pile: every card is asked about on its own. */
  mixed: boolean;
  setMixed: (mixed: boolean) => void;
}

/** What is said about the edition of all cards, for `OneQuestion`. */
export function useEditions(session: ScanSession | undefined) {
  const change = useEditionForAll();
  const [mixedHere, setMixedHere] = useState<boolean>(); // at once, before the server says so
  const same = session?.settings.same_for_all;
  const edition: EditionForAll = {
    open: same?.first_edition === null,
    mixed: mixedHere ?? same?.mixed_editions ?? false,
    setMixed: (on) => {
      setMixedHere(on);
      change.run(on ? "mixed" : "ask");
    },
  };
  return { edition, change };
}

/**
 * The question about a card with its choices. `revision`: of the card in the list. `holds`: what is shown stays until
 * that revision moves on, e.g. while a later reading waits to be looked at.
 */
export function useQuestion(id: string, revision: number, holds = false) {
  const details = useQuery(detailsQuery(id));
  const [kept, setKept] = useState<Details>();
  const newest = details.data;
  const data = holds && kept && newest && newest.revision > revision ? kept : newest;
  if (holds && data !== kept) setKept(data);
  const card = data?.card_id ?? null;
  // The other printings add a button beside "None of these"; so the question comes with them.
  const printings = useQuery({ ...printingsQuery(card ?? 0), enabled: card !== null });
  const arrived = useArrived(details.isPending, printings.isLoading);
  const shown = arrived ? data : undefined;
  // From before the card changed, e.g. was skipped: an answer to that would be refused. The new ones are on their way.
  // The question stays where it is, with what was entered and with the word that an answer was not saved.
  const isOld = shown !== undefined && shown.revision < revision && details.isFetching;
  return { details, shown, isOld };
}
