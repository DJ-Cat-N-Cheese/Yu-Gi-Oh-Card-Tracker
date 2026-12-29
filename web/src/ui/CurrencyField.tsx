import "./CurrencyField.css";

import { useLayoutEffect, useRef } from "react";

import { CURRENCIES, type KnownRate, readRate } from "../data/currency";
import { Button } from "./Button";
import { Select } from "./Field";
import { Field, type InputProps } from "./FieldFrame";
import { Icon } from "./Icon";
import { useInSight } from "./useInSight";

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

/**
 * What one euro was worth in another currency, with what that makes of the `amount` (main unit). Check the text with
 * `checkRate` and send `rateOf(text)`, both in `data/currency.ts`, or let `useRate` do both. `was`: what the amount
 * was in euro until now. `known`: the rate of that day, to compare with; one
 * that looks wrong is named at once and can be saved all the same.
 */
export function RateField({ currency, amount, was, known, onUse, error, hint, ...input }: {
  currency: string; amount: number | null; was?: number | undefined; known?: KnownRate | null | undefined; onUse?: (() => void) | undefined; value: string;
} & Omit<InputProps, "label" | "value">) {
  const reading = readRate(input.value, currency, amount, known, was);
  const place = useRef<HTMLDivElement>(null);
  // What is typed takes the place of the known rate, and does not stand behind it (12 and 12.5 were 1212.5): also if that
  // comes when somebody is already in the field, or just as they go into it.
  const control = useRef<HTMLInputElement>(null);
  const typed = useRef<string>(undefined);
  const entering = useRef(false); // the press that goes into the field
  useLayoutEffect(() => {
    if (input.value === typed.current) return;
    typed.current = undefined;
    if (control.current === document.activeElement) control.current?.select();
  }, [input.value]);
  function finishEntering(field: HTMLInputElement): void {
    if (entering.current && field.selectionStart === field.selectionEnd) field.select();
    entering.current = false;
  }
  useInSight(place, reading?.doubt, { only: ".dialog" }); // not under the bar of the window while somebody types
  return (
    <div className="rate" ref={place}>
      <Field
        label={`${currency} for 1 €`} hint={hint} error={error}
        answer={reading && (reading.doubt ? <span className="rate-doubt"><Icon name="warning" /><span>{reading.doubt}</span></span> : reading.result)}
      >
        {(props) => (
          <input
            type="text" inputMode="decimal" autoComplete="off" {...input} {...props} ref={control}
            onMouseDown={(event) => {
              input.onMouseDown?.(event);
              const field = event.currentTarget;
              entering.current = event.button === 0 && field !== document.activeElement && field.value !== typed.current;
              if (!entering.current) return;
              // Let go beside the field, there is no click.
              window.addEventListener("mouseup", ({ target }) => {
                if (target !== field) finishEntering(field);
              }, { once: true });
            }}
            onBlur={(event) => {
              input.onBlur?.(event);
              entering.current = false;
            }}
            // Only after the press: by then every browser has set the cursor. A first press selects the whole
            // rate, unless somebody dragged over a part of it.
            onClick={(event) => {
              input.onClick?.(event);
              finishEntering(event.currentTarget);
            }}
            onFocus={(event) => {
              input.onFocus?.(event);
              if (!entering.current && event.currentTarget.value !== typed.current) event.currentTarget.select();
            }}
            onInput={(event) => {
              typed.current = event.currentTarget.value; // not in onChange: a 4 typed over a 4 is no change
            }}
          />
        )}
      </Field>
      {reading?.doubt && !error && known && onUse && <Button small onClick={onUse}>Use {known.per_eur}</Button>}
    </div>
  );
}
