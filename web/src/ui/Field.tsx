import { type ComponentProps, type ReactNode, useId, useRef } from "react";

import { IconButton } from "./Button";
import { Field, type FieldTexts } from "./FieldFrame";
import { Icon } from "./Icon";

export { AmountField, DateField, SetCodeField } from "./ReadField";
export { PasswordField, TextField } from "./TextField";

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

/** The system's own list, for a short and fixed choice. `before`: a sign for what is chosen, such as its flag. */
export function Select({ label, hint, error, before, children, ...select }: FieldTexts & { before?: ReactNode } & Omit<ComponentProps<"select">, "id" | "className">) {
  return (
    <Field label={label} hint={hint} error={error}>
      {(control) => (
        <>
          {before}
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

/** The tick box of a row or tile. `bare`: it already stands in a label. `some`: only a part of what it stands for is ticked. */
export function Tick({ name, checked, some = false, onChange, bare = false }: { name: string; checked: boolean; some?: boolean | undefined; onChange: (checked: boolean) => void; bare?: boolean }) {
  const Frame = bare ? "span" : "label";
  return (
    <Frame className="check">
      <input type="checkbox" aria-label={`Select ${name}`} checked={checked} ref={(input) => { if (input) input.indeterminate = some && !checked; }} onChange={(event) => onChange(event.target.checked)} />
      <i>
        <Icon name={some && !checked ? "minus" : "check"} />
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
