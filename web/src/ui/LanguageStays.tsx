import type { Library } from "../data/library";
import { codeOnCard, letteredCode, splitSetCode } from "../data/setCodes";
import { Button } from "./Button";
import { CheckBox } from "./Field";
import type { WithoutLetters } from "./useWithoutLetters";

interface LanguageStaysProps {
  code: WithoutLetters;
  library: Library | undefined;
  /** Only needed if the code may have letters. */
  onChange?: (language: string) => void;
  /** Can it be stored without letters? Not on a card that is saved already. */
  mayLack?: boolean;
}

/**
 * A typed set code only chooses the printing. If its letters say another language than the card has, one press changes
 * that too. Without letters it means the printing that the catalog lists with them, unless somebody says otherwise.
 */
export function LanguageStays({ code: { typed: code, language, listed, isOther, on, set }, library, onChange, mayLack = true }: LanguageStaysProps) {
  const { regions = {}, languages = [] } = library?.vocabulary ?? {};
  if (!code) return null;
  const stored = language && !on ? codeOnCard(letteredCode(code, listed.map((one) => one.set_code), regions), language, regions) : code;
  const nameOf = (id: string | undefined) => languages.find((one) => one.id === id)?.label;
  const said = regions[splitSetCode(code, regions)[1]];
  return (
    <>
      {stored !== code && (
        <p className="small" role="status">
          Language stays {nameOf(language!) ?? language}: {stored}. {said && onChange && nameOf(said) && <Button small onClick={() => onChange(said)}>Change to {nameOf(said)}</Button>}
        </p>
      )}
      {isOther && mayLack && <CheckBox label={`The card says ${code}, without letters`} checked={on} onChange={({ target }) => set(target.checked)} />}
    </>
  );
}
