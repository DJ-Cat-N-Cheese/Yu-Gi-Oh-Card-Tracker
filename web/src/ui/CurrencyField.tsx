import { CURRENCIES } from "../data/currency";
import { Select, TextField } from "./Field";
import type { InputProps } from "./FieldFrame";

interface CurrencySelectProps {
  label?: string;
  /** `null`: nobody has said it yet; it is asked, never assumed. */
  value: string | null;
  onChange: (currency: string) => void;
  busy?: boolean;
}

/** In which currency something was paid. */
export function CurrencySelect({ label = "Currency", value, onChange, busy = false }: CurrencySelectProps) {
  return (
    <Select label={label} value={value ?? ""} aria-busy={busy || undefined} onChange={({ target }) => onChange(target.value)}>
      {value === null && <option value="" disabled>Choose the currency</option>}
      {[...new Set([...CURRENCIES, ...(value === null ? [] : [value])])].map((one) => <option key={one}>{one}</option>)}
    </Select>
  );
}

/** What one euro was worth in another currency; start it with `rateText`. Check the text with `checkRate` and send `rateOf(text)`, both in `data/currency.ts`. */
export function RateField({ currency, ...props }: { currency: string } & Omit<InputProps, "label">) {
  return <TextField label={`${currency} for 1 €`} inputMode="decimal" autoComplete="off" {...props} />;
}
