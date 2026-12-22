import { TextField } from "../../ui/Field";
import { Note } from "../../ui/Note";
import { useField } from "../../ui/useField";

/** For a change to everything, because nothing is filtered: the number has to be typed. */
export function useGuard(needed: boolean, count: number) {
  const words = count.toLocaleString("en-US");
  const field = useField("", (text) => (!needed || text.replaceAll(/[\s.,]/g, "") === `${count}` ? undefined : `Type ${words}, or set a filter first`));
  return {
    field,
    /** `what`: "change your whole collection, 540 copies" */
    note: (what: string) => needed && (
      <Note kind="warn">
        <b>No filter is set.</b> This would {what}.
        <TextField label={`Type ${words} to go on`} inputMode="numeric" autoComplete="off" {...field.props} />
      </Note>
    ),
  };
}
