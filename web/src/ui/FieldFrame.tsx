import "./Field.css";

import { type ComponentProps, type ReactNode, useId } from "react";

import { Icon } from "./Icon";

export interface FieldTexts {
  label: string;
  hint?: ReactNode;
  /** What is wrong and how to put it right. Shown at the field and read with it. */
  error?: string | undefined;
  /** What the app understood, or its question. An error takes its place. */
  answer?: ReactNode;
}

interface Described {
  id: string;
  "aria-describedby": string | undefined;
  "aria-invalid": true | undefined;
}

/** Label, hint and error around one control. */
export function Field({ label, hint, error, answer, children }: FieldTexts & { children: (control: Described) => ReactNode }) {
  const id = useId();
  const described = [hint && `${id}-hint`, (error || answer) && `${id}-line`].filter(Boolean).join(" ") || undefined;
  return (
    <div className="field">
      <label htmlFor={id}>{label}</label>
      <div className="input">{children({ id, "aria-describedby": described, "aria-invalid": error ? true : undefined })}</div>
      {hint && <small id={`${id}-hint`}>{hint}</small>}
      {/* There from the start: only then is its text read out when it comes. */}
      <span className={error ? "field-line field-error" : "field-line"} id={`${id}-line`} aria-live="polite">
        {error ? <><Icon name="warning" /><span>{error}</span></> : answer}
      </span>
    </div>
  );
}

export type InputProps = Omit<FieldTexts, "answer"> & Omit<ComponentProps<"input">, "id" | "className">;
