import { useState } from "react";

import { usePreferences, useRememberChoice } from "./preferences";

type Choice = boolean | number | string | readonly string[];
type Name = `${string}.${string}`;

/** What was remembered, if this version of the page still knows it. `allowed`: the values, or for a list what may be in it. */
export function known<Value extends Choice>(stored: unknown, otherwise: Value, allowed?: readonly unknown[]): Value {
  if (Array.isArray(otherwise)) {
    return Array.isArray(stored) ? (stored.filter((one) => typeof one === "string" && (!allowed || allowed.includes(one))) as unknown as Value) : otherwise;
  }
  return typeof stored === typeof otherwise && (!allowed || allowed.includes(stored)) ? (stored as Value) : otherwise;
}

/**
 * A choice that a page remembers, the same on every device:
 *
 *     const [look, setLook] = useChoice("storages.look", "tiles", ["tiles", "list"]);
 *
 * The name is the page and the choice, in small letters. `otherwise` is what holds until somebody chooses; values that
 * are not in `allowed` count as not chosen. What stands in the address comes first: `params.get("sort") ?? sort`.
 * It is shown at once, and if it cannot be saved it holds until the page is left.
 */
export function useChoice(name: Name, otherwise: boolean): [boolean, (value: boolean) => void];
export function useChoice<One extends string | number>(name: Name, otherwise: NoInfer<One>, allowed: readonly One[]): [One, (value: One) => void];
export function useChoice<One extends string>(name: Name, otherwise: readonly NoInfer<One>[], allowed: readonly One[]): [readonly One[], (value: readonly One[]) => void];
export function useChoice(name: Name, otherwise: Choice, allowed?: readonly unknown[]): [Choice, (value: never) => void] {
  const preferences = usePreferences();
  const remember = useRememberChoice();
  const [here, setHere] = useState<Choice>(); // for a page whose preferences could not be loaded
  const choose = (next: Choice) => {
    setHere(next);
    remember({ choices: { [name]: typeof next === "object" ? [...next] : next } });
  };
  return [known(preferences ? preferences.choices?.[name] : here, otherwise, allowed), choose];
}
