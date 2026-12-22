import { type ChangeEvent, useState } from "react";

import { closeMessage, isOpen, say } from "./say";

/**
 * A field that is checked. The message comes when the field is left, never while the first letters are typed, and goes
 * as soon as the text is right. `check` says what is wrong and how to put it right.
 *
 *     const name = useField("", (text) => (text.trim() ? undefined : "Enter a name"));
 *     <TextField label="Name" {...name.props} />
 *
 * Amounts, days and set codes have hooks of their own in `useReadField.ts`.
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
 * the first and names them. Call it in `onSubmit` with `event.currentTarget`.
 */
export function fieldsReady(form: HTMLFormElement, fields: Checked[]): boolean {
  const wrong = fields.filter(({ problem }) => problem !== undefined);
  wrong.forEach(({ show }) => show());
  if (wrong.length > 0) {
    requestAnimationFrame(() => {
      const marked = [...form.querySelectorAll<HTMLInputElement | HTMLSelectElement>('[aria-invalid="true"]')];
      marked[0]?.focus();
      if (marked.length > 0) sayUntilRight(marked);
    });
  }
  return wrong.length === 0;
}

let message = -1;
/** The message goes with the first of these fields that is right, or with the form: then it is no longer true. */
function sayUntilRight(marked: (HTMLInputElement | HTMLSelectElement)[]): void {
  closeMessage(message);
  const own = (message = say(whatIsWrong(marked)));
  const observer = new MutationObserver(() => {
    const isTrue = marked.every((field) => field.isConnected && field.getAttribute("aria-invalid") === "true");
    if (!isTrue) closeMessage(own);
    if (!isOpen(own)) observer.disconnect();
  });
  observer.observe(document.body, { subtree: true, childList: true, attributeFilter: ["aria-invalid"] });
}

const nameOf = (field: HTMLInputElement | HTMLSelectElement) => field.labels?.[0]?.textContent.trim() || field.getAttribute("aria-label") || "";

/** "2 fields are missing: Rarity, Price" for those that are empty, "Check: Date" for the others. */
function whatIsWrong(marked: (HTMLInputElement | HTMLSelectElement)[]): string {
  const empty = marked.filter(({ value }) => value.trim() === "").map(nameOf);
  const other = marked.filter(({ value }) => value.trim() !== "").map(nameOf);
  return [
    empty.length > 0 && `${empty.length === 1 ? "1 field is" : `${empty.length} fields are`} missing: ${empty.join(", ")}`,
    other.length > 0 && `Check: ${other.join(", ")}`,
  ].filter(Boolean).join(". ");
}
