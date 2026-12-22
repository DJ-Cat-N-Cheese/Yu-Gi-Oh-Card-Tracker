import { useState } from "react";

import type { Library } from "../data/library";
import { codeOnCard, letteredCode } from "../data/setCodes";

/**
 * A typed code without letters that the catalog has only with them, such as DS11-012, means that printing, unless
 * somebody says that the card has none. `listed`: the printings of the card in the catalog.
 */
export function useWithoutLetters(typed: string | null, language: string | null | undefined, listed: readonly { set_code: string }[], library: Library | undefined) {
  const [asWritten, setAsWritten] = useState<string>(); // the code of which somebody said it
  const regions = library?.vocabulary.regions ?? {};
  const meant = typed === null ? null : letteredCode(typed, listed.map((one) => one.set_code), regions);
  const isOther = typed !== null && meant !== typed;
  const on = isOther && asWritten === typed;
  return {
    /** The code means another one, unless `on`. */
    isOther,
    /** Somebody says that the card has no letters. */
    on,
    typed, language, listed,
    /** The code of the catalog that it means. */
    meant: on ? typed : meant,
    /** As it is stored on a card in this language. */
    stored: isOther && !on ? codeOnCard(meant!, language, regions) : typed,
    set: (says: boolean) => setAsWritten(says ? typed! : undefined),
  };
}

export type WithoutLetters = ReturnType<typeof useWithoutLetters>;
