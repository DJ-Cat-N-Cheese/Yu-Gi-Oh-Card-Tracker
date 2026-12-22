import "./ChangedMeanwhile.css";

import type { FormStart } from "../data/formStart";
import { Button } from "./Button";
import { Note } from "./Note";

type Fields<Values> = { [Key in keyof Values]: readonly [label: string, text?: (value: Values[Key]) => string] };

/** Stands at a form with `useFormStart`: what another device changed while it was open, and the choice where both changed the same. */
export function ChangedMeanwhile<Values extends object>({ form, fields }: { form: FormStart<Values>; fields: Fields<Values> }) {
  const { live, mine, opened, conflicts, moved, note, startAnew, keepMine, takeOther } = form;
  const text = <Key extends keyof Values>(values: Values, key: Key): string => {
    const [, say = (value: unknown) => (Array.isArray(value) ? value.join(", ") : String(value ?? ""))] = fields[key];
    return say(values[key]).trim() || "nothing";
  };
  const press = (what: () => void) => () => {
    what();
    // The button goes. The next choice gets the focus, or the place where it was.
    requestAnimationFrame(() => (note.current?.querySelector("button") ?? note.current)?.focus());
  };
  return (
    <div role="alert" className="changed" ref={note} tabIndex={-1}>
      {conflicts.map((key) => (
        <Note
          key={key} kind="warn"
          action={<>
            <Button small aria-label={`Keep mine: ${fields[key][0]}`} onClick={press(() => keepMine(key))}>Keep mine</Button>
            <Button small aria-label={`Take the other: ${fields[key][0]}`} onClick={press(() => takeOther(key))}>Take the other</Button>
          </>}
        >
          <b>{fields[key][0]}</b> was changed elsewhere too.
          <dl><dt>Elsewhere</dt><dd>{text(live, key)}</dd><dt>Yours</dt><dd>{text(mine, key)}</dd></dl>
        </Note>
      ))}
      {moved.length > 0 && (
        <Note action={<Button small onClick={press(() => startAnew())}>OK</Button>}>
          Changed while this was open:
          <dl>{moved.map((key) => <div key={key}><dt>{fields[key][0]}</dt><dd>{text(live, key)}<small>before: {text(opened, key)}</small></dd></div>)}</dl>
        </Note>
      )}
    </div>
  );
}
