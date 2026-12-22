import { type ChangeEvent, useState } from "react";

/**
 * A field that is checked. The message comes when the field is left, never while the first letters are typed, and goes
 * as soon as the text is right. `check` says what is wrong and how to put it right.
 *
 *     const price = useField("", (text) => (readAmount(text) === null ? "Enter an amount, for example 12.50" : undefined));
 *     <AmountField label="Price" {...price.props} />
 */
export function useField(start: string, check: (text: string) => string | undefined) {
  const [value, setValue] = useState(start);
  const [shown, setShown] = useState(false);
  const problem = check(value);
  return {
    value,
    set: setValue,
    /** What is wrong now, also if it does not show yet. */
    problem,
    /** Shows what is wrong, for the Save button; see `fieldsReady`. */
    show: () => setShown(true),
    props: {
      value,
      error: shown ? problem : undefined,
      onChange: (event: ChangeEvent<HTMLInputElement>) => {
        setValue(event.target.value);
        if (!check(event.target.value)) setShown(false);
      },
      onBlur: () => setShown(value.trim() !== "" && problem !== undefined),
    },
  };
}

type Checked = Pick<ReturnType<typeof useField>, "problem" | "show">;

/**
 * For Save, which is never silently grey: true if all fields are right. Otherwise it marks the wrong ones and goes to
 * the first. Call it in `onSubmit` with `event.currentTarget`.
 */
export function fieldsReady(form: HTMLFormElement, fields: Checked[]): boolean {
  const wrong = fields.filter(({ problem }) => problem !== undefined);
  wrong.forEach(({ show }) => show());
  if (wrong.length > 0) requestAnimationFrame(() => form.querySelector<HTMLElement>('[aria-invalid="true"]')?.focus());
  return wrong.length === 0;
}
