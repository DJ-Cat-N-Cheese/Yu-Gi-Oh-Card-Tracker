import { type ComponentProps, type ReactNode, useId, useRef, useState } from "react";

import { IconButton } from "./Button";
import { Field, type FieldTexts, type InputProps } from "./FieldFrame";
import { Icon } from "./Icon";

export { readAmount, readDate } from "../data/reading";
export { AmountField, DateField, SetCodeField } from "./ReadField";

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
