import type { Library } from "../data/library";
import { codeOnCard, splitSetCode } from "../data/setCodes";
import { Button } from "./Button";

interface LanguageStaysProps {
  /** As it was typed. */
  code: string | null;
  /** The one of the card. */
  language: string | null | undefined;
  library: Library | undefined;
  onChange: (language: string) => void;
}

/** A typed set code only chooses the printing. If its letters say another language than the card has, one press changes that too. */
export function LanguageStays({ code, language, library, onChange }: LanguageStaysProps) {
  const { regions = {}, languages = [] } = library?.vocabulary ?? {};
  if (!code || !language) return null;
  const stored = codeOnCard(code, language, regions);
  if (stored === code) return null;
  const nameOf = (id: string | undefined) => languages.find((one) => one.id === id)?.label;
  const said = regions[splitSetCode(code, regions)[1]];
  return (
    <p className="small" role="status">
      Language stays {nameOf(language) ?? language}: {stored}. {said && nameOf(said) && <Button small onClick={() => onChange(said)}>Change to {nameOf(said)}</Button>}
    </p>
  );
}
