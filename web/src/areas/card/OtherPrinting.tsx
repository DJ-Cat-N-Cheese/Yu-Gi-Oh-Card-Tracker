import { groupOf, type Library } from "../../data/library";
import { Select, TextField } from "../../ui/Field";
import { LanguageStays } from "../../ui/LanguageStays";
import { useField } from "../../ui/useField";
import { useWithoutLetters } from "../../ui/useWithoutLetters";
import { readCode } from "./setCode";

/**
 * The code and the rarity as they are on the card, for a printing that the catalog does not have. A code without letters
 * that it has with them means that one, in the language of the copy, unless somebody says that the card has none.
 */
export function useOtherPrinting(library: Library, on: boolean, card: number, language: string, start = { code: "", rarity: "" }) {
  const { printings, printingsOfCard } = library;
  const read = (text: string) => readCode(text, (one) => one !== "" && (one === start.code || printings.code.includes(one)));
  const code = useField(start.code, (text) => (!on || read(text) ? undefined : "Enter the code on the card, for example LOB-EN001"));
  const rarity = useField(start.rarity, (text) => (!on || text ? undefined : "Choose the rarity"));
  const typed = read(code.value) ?? code.value.trim();
  const listed = [...groupOf(printingsOfCard, card)].map((one) => ({ set_code: printings.code[one]! }));
  const without = useWithoutLetters(typed, language, listed, library);
  return { code, rarity, fields: [code, rarity], without, typed: on ? { code: without.isOther ? without.stored! : typed, rarity: rarity.value } : undefined };
}

export function OtherPrinting({ library, other: { code, rarity, without } }: { library: Library; other: ReturnType<typeof useOtherPrinting> }) {
  const { vocabulary } = library;
  return (
    <>
      <div className="card-add-other">
        <TextField label="Set code" autoComplete="off" autoCapitalize="characters" spellCheck={false} hint="As it is on the card" {...code.props} />
        <Select label="Rarity" value={rarity.value} error={rarity.props.error} onChange={(event) => rarity.set(event.target.value)}>
          <option value="" disabled>Choose a rarity</option>
          {rarity.value && !vocabulary.rarities.some((one) => one.id === rarity.value) && <option>{rarity.value}</option>}
          {vocabulary.rarities.map((one) => <option key={one.id} value={one.id}>{one.label}</option>)}
        </Select>
      </div>
      {without.isOther && <LanguageStays code={without} library={library} />}
    </>
  );
}
