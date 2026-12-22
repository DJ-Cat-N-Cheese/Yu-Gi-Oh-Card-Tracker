import { type ComponentProps, type ReactNode, useId, useState } from "react";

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
