import type { Library } from "../../data/library";
import { Select, TextField } from "../../ui/Field";
import { useField } from "../../ui/useField";
import { readCode } from "./setCode";

/** The code and the rarity as they are on the card, for a printing that the catalog does not have. */
export function useOtherPrinting({ printings }: Library, on: boolean, start = { code: "", rarity: "" }) {
  const read = (text: string) => readCode(text, (one) => one !== "" && (one === start.code || printings.code.includes(one)));
  const code = useField(start.code, (text) => (!on || read(text) ? undefined : "Enter the code on the card, for example LOB-EN001"));
  const rarity = useField(start.rarity, (text) => (!on || text ? undefined : "Choose the rarity"));
  return { code, rarity, fields: [code, rarity], typed: on ? { code: read(code.value) ?? code.value.trim(), rarity: rarity.value } : undefined };
}

export function OtherPrinting({ library: { vocabulary }, other: { code, rarity } }: { library: Library; other: ReturnType<typeof useOtherPrinting> }) {
  return (
    <div className="card-add-other">
      <TextField label="Set code" autoComplete="off" autoCapitalize="characters" spellCheck={false} hint="As it is on the card" {...code.props} />
      <Select label="Rarity" value={rarity.value} error={rarity.props.error} onChange={(event) => rarity.set(event.target.value)}>
        <option value="" disabled>Choose a rarity</option>
        {rarity.value && !vocabulary.rarities.some((one) => one.id === rarity.value) && <option>{rarity.value}</option>}
        {vocabulary.rarities.map((one) => <option key={one.id} value={one.id}>{one.label}</option>)}
      </Select>
    </div>
  );
}
