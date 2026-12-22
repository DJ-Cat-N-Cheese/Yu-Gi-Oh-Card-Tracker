// A file of its own for the sign-in form, which is in the first load. Everybody else takes them from ./Field.
import { useState } from "react";

import { IconButton } from "./Button";
import { Field, type InputProps } from "./FieldFrame";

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
