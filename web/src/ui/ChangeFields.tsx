import type { Vocabulary } from "../data/library";
import { Select } from "./Field";
import { Flag } from "./Flag";

/** Stands for a field that is left alone. */
export const KEEP = "keep";
export const LEAVE = "Leave as is";
export const EDITIONS = [KEEP, "1st", "unlimited"];

export interface FieldChoice {
  language: string;
  condition: string;
  edition: string;
}
export const NOTHING: FieldChoice = { language: KEEP, condition: KEEP, edition: KEEP };

/** As `changeOperations` takes it: only what was chosen. */
export const chosenFields = ({ language, condition, edition }: FieldChoice) => ({
  ...(language !== KEEP && { language }),
  ...(condition !== KEEP && { condition }),
  ...(edition !== KEEP && { firstEdition: edition === "1st" }),
});

/** What many copies are to become. Every field can be left as it is. */
export function ChangeFields({ vocabulary, value, onChange }: { vocabulary: Vocabulary; value: FieldChoice; onChange: (changes: Partial<FieldChoice>) => void }) {
  return (
    <>
      <Select label="Language" before={value.language !== KEEP && <Flag language={value.language} />} value={value.language} onChange={(event) => onChange({ language: event.target.value })}>
        <option value={KEEP}>{LEAVE}</option>
        {vocabulary.languages.map((one) => <option key={one.id} value={one.id}>{one.label}</option>)}
      </Select>
      <Select label="Condition" value={value.condition} onChange={(event) => onChange({ condition: event.target.value })}>
        <option value={KEEP}>{LEAVE}</option>
        {vocabulary.conditions.map((one) => <option key={one.id} value={one.id}>{one.label}</option>)}
      </Select>
      <Select label="Edition" value={value.edition} onChange={(event) => onChange({ edition: event.target.value })}>
        <option value={KEEP}>{LEAVE}</option>
        <option value="1st">1st edition</option>
        <option value="unlimited">Unlimited</option>
      </Select>
    </>
  );
}
