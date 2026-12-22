import "./Field.css";

import { type ComponentProps, type ReactNode, useId, useRef, useState } from "react";

import { IconButton } from "./Button";
import { Icon } from "./Icon";

interface FieldTexts {
  label: string;
  hint?: ReactNode;
  /** What is wrong and how to put it right. Shown at the field and read with it. */
  error?: string | undefined;
}

interface Described {
  id: string;
  "aria-describedby": string | undefined;
  "aria-invalid": true | undefined;
}

/** Label, hint and error around one control. */
function Field({ label, hint, error, children }: FieldTexts & { children: (control: Described) => ReactNode }) {
  const id = useId();
  const described = [hint && `${id}-hint`, error && `${id}-error`].filter(Boolean).join(" ") || undefined;
  return (
    <div className="field">
      <label htmlFor={id}>{label}</label>
      <div className="input">{children({ id, "aria-describedby": described, "aria-invalid": error ? true : undefined })}</div>
      {hint && <small id={`${id}-hint`}>{hint}</small>}
      {error && (
        <span className="field-error" id={`${id}-error`}>
          <Icon name="warning" />
          {error}
        </span>
      )}
    </div>
  );
}

type InputProps = FieldTexts & Omit<ComponentProps<"input">, "id" | "className">;

export function TextField({ label, hint, error, ...input }: InputProps) {
  return (
    <Field label={label} hint={hint} error={error}>
      {(control) => <input type="text" {...input} {...control} />}
    </Field>
  );
}

export function TextArea({ label, hint, error, ...area }: FieldTexts & Omit<ComponentProps<"textarea">, "id" | "className">) {
  return (
    <Field label={label} hint={hint} error={error}>
      {(control) => <textarea rows={4} {...area} {...control} />}
    </Field>
  );
}

/** An amount of money. The value stays text, because "3," on the way to "3,50" is no number yet; see `readAmount`. */
export function AmountField({ currency = "€", ...input }: InputProps & { currency?: string }) {
  const { label, hint, error, ...rest } = input;
  return (
    <Field label={label} hint={hint} error={error}>
      {(control) => (
        <>
          <span aria-hidden="true">{currency}</span>
          <input type="text" inputMode="decimal" autoComplete="off" {...rest} {...control} />
        </>
      )}
    </Field>
  );
}

/** The amount in cents: `3`, `3.50` and `3,50`. Null for anything else, also for more than two decimals. */
export function readAmount(text: string): number | null {
  const parts = text.trim().match(/^(\d{1,9})(?:[.,](\d{1,2}))?$/);
  return parts ? Number(parts[1]) * 100 + Number((parts[2] ?? "").padEnd(2, "0")) : null;
}

/** The system's own calendar. The value is `2026-12-22`. */
export function DateField(input: Omit<InputProps, "type">) {
  const { label, hint, error, ...rest } = input;
  return (
    <Field label={label} hint={hint} error={error}>
      {(control) => <input type="date" {...rest} {...control} />}
    </Field>
  );
}

interface SearchInputProps {
  /** Its name, and what it says while it is empty. */
  label: string;
  value: string;
  onChange: (value: string) => void;
}

/** A field that searches while typing. The cross empties it and keeps the focus. */
export function SearchInput({ label, value, onChange }: SearchInputProps) {
  const input = useRef<HTMLInputElement>(null);
  return (
    <div className="input input--search">
      <Icon name="search" />
      <input
        ref={input}
        type="search"
        aria-label={label}
        placeholder={label}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        autoCapitalize="none"
        autoCorrect="off"
        spellCheck={false}
        enterKeyHint="search"
      />
      {value && (
        <IconButton
          icon="close"
          label="Clear search"
          onClick={() => {
            onChange("");
            input.current?.focus();
          }}
        />
      )}
    </div>
  );
}

export function PasswordField({ label, hint, error, ...input }: Omit<InputProps, "type">) {
  const [shown, setShown] = useState(false);
  return (
    <Field label={label} hint={hint} error={error}>
      {(control) => (
        <>
          <input {...input} {...control} type={shown ? "text" : "password"} autoCapitalize="none" spellCheck={false} />
          <IconButton icon="eye" label="Show password" aria-pressed={shown} onClick={() => setShown(!shown)} />
        </>
      )}
    </Field>
  );
}

/** The system's own list, for a short and fixed choice. */
export function Select({ label, hint, error, children, ...select }: FieldTexts & Omit<ComponentProps<"select">, "id" | "className">) {
  return (
    <Field label={label} hint={hint} error={error}>
      {(control) => (
        <>
          <select {...select} {...control}>
            {children}
          </select>
          <Icon name="down" />
        </>
      )}
    </Field>
  );
}

type TickProps = { label: ReactNode } & Omit<ComponentProps<"input">, "type" | "className">;

export function CheckBox({ label, ...input }: TickProps) {
  return (
    <label className="check">
      <input type="checkbox" {...input} />
      <i>
        <Icon name="check" />
      </i>
      <span>{label}</span>
    </label>
  );
}

/** One of a few that need a line each. For short words use `Segmented`. */
export function RadioList<Value extends string>({ label, value, options, onChange }: { label: string; value: Value; options: readonly { value: Value; label: ReactNode }[]; onChange: (value: Value) => void }) {
  const name = useId();
  return (
    <fieldset className="radios">
      <legend>{label}</legend>
      {options.map((option) => (
        <label key={option.value} className="check">
          <input type="radio" name={name} checked={option.value === value} onChange={() => onChange(option.value)} />
          <i />
          <span>{option.label}</span>
        </label>
      ))}
    </fieldset>
  );
}

/** The tick box of a row or tile. `bare`: it already stands in a label. */
export function Tick({ name, checked, onChange, bare = false }: { name: string; checked: boolean; onChange: (checked: boolean) => void; bare?: boolean }) {
  const Frame = bare ? "span" : "label";
  return (
    <Frame className="check">
      <input type="checkbox" aria-label={`Select ${name}`} checked={checked} onChange={(event) => onChange(event.target.checked)} />
      <i>
        <Icon name="check" />
      </i>
    </Frame>
  );
}

/** For a setting that takes effect at once. Inside a form with a Save button use `CheckBox`. */
export function Switch({ label, ...input }: TickProps) {
  return (
    <label className="switch">
      <span>{label}</span>
      <input type="checkbox" role="switch" {...input} />
      <i />
    </label>
  );
}
