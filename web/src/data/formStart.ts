import { useRef, useState } from "react";

const same = (one: unknown, other: unknown): boolean => JSON.stringify(one ?? null) === JSON.stringify(other ?? null);
const keysOf = <Values extends object>(values: Values) => Object.keys(values) as (keyof Values & string)[];

/** A list such as tags: what was added and taken away here is done to the list as it is now. */
const merged = (mine: readonly unknown[], was: readonly unknown[], now: readonly unknown[]): unknown[] =>
  [...now.filter((one) => mine.includes(one) || !was.includes(one)), ...mine.filter((one) => !was.includes(one) && !now.includes(one))];

export interface Start<Values> {
  /** What each field is compared with. */
  start: Values;
  /** What the window showed when it was opened. */
  opened: Values;
}

/**
 * What a form that is open makes of newer values. `put` goes into the fields nobody touched here, and into lists.
 * `conflicts` were changed here and there, and only a person can choose.
 */
export function follow<Values extends object>({ start, opened }: Start<Values>, mine: Values, live: Values) {
  const next = { start: { ...start }, opened: { ...opened } };
  const put: Partial<Values> = {};
  const conflicts: (keyof Values & string)[] = [];
  let isNew = false;
  for (const key of keysOf(live)) {
    const [was, now, own] = [start[key], live[key], mine[key]];
    if (same(now, was)) continue;
    if (same(own, now) || !(key in start)) next.opened[key] = now;
    if (same(own, now)) { /* the same was entered on both sides */ }
    else if (same(own, was)) put[key] = now;
    else if (Array.isArray(own) && Array.isArray(was) && Array.isArray(now)) put[key] = merged(own, was, now) as typeof now;
    else {
      conflicts.push(key);
      continue;
    }
    next.start[key] = now;
    isNew = true;
  }
  return { next, put, conflicts, isNew };
}

/**
 * For every form that changes something that is there already. While it is open, another device may change the same:
 *
 *     const form = useFormStart(live, { name, notes }, (values) => { if (values.name !== undefined) setName(values.name); ... });
 *     const submit = () => form.isClear() && save.run(...);
 *     <ChangedMeanwhile form={form} fields={{ name: ["Name"], notes: ["Notes"] }} />
 *
 * `live` is what the server has, in the form of the fields; `mine` what the fields hold. Fields nobody touched follow
 * the server, so all but `conflicts` always start from `live`: compare with it, and send its revision or its values as
 * `expected`. What was typed is never replaced; if the same field changed elsewhere, `isClear` leads to the choice.
 */
export function useFormStart<Values extends object>(live: Values, mine: Values, put: (values: Partial<Values>) => void) {
  const [state, setState] = useState<Start<Values>>({ start: live, opened: live });
  const note = useRef<HTMLDivElement>(null);
  const { next, put: newer, conflicts, isNew } = follow(state, mine, live);
  if (isNew) {
    setState(next);
    if (keysOf(newer).length > 0) put(newer);
  }
  const settle = (key: keyof Values) =>
    setState(({ start, opened }) => ({ start: { ...start, [key]: live[key] }, opened: { ...opened, [key]: live[key] } }));
  return {
    live, mine, note, conflicts,
    opened: state.opened,
    /** Those that were changed here. */
    changed: keysOf(live).filter((key) => !same(mine[key], live[key])),
    /** Those that show something else than at first, because it changed elsewhere. */
    moved: keysOf(live).filter((key) => !conflicts.includes(key) && !same(state.opened[key], state.start[key])),
    /** The window shows these values from now on, and nothing counts as moved: after a change of its own, or once somebody has seen it. */
    startAnew: (values: Values = state.start) => setState({ start: values, opened: values }),
    keepMine: settle,
    takeOther: (key: keyof Values) => {
      put({ [key]: live[key] } as unknown as Partial<Values>);
      settle(key);
    },
    /** For Save: false while something has to be chosen; it then goes there. */
    isClear: (): boolean => {
      if (conflicts.length > 0) note.current?.querySelector("button")?.focus();
      return conflicts.length === 0;
    },
  };
}

export type FormStart<Values extends object> = ReturnType<typeof useFormStart<Values>>;
