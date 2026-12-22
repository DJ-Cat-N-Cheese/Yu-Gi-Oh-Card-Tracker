import { expect, test } from "vitest";

import type { Action, Duel } from "./duel";
import cases from "./expect.cases.json";
import { expected } from "./expect";

/** The steps follow one another; each names only what is different afterwards, as `turn` or `p1.hand`. */
let state = cases.start as unknown as Duel;
const real = (cases.steps as unknown as { action: Action; changed: Record<string, unknown> }[]).map(({ action, changed }) => {
  const before = state;
  const after = structuredClone(before) as unknown as Record<string, Record<string, unknown>>;
  for (const [path, value] of Object.entries(changed)) {
    const [name, part] = path.split(".") as [string, string?];
    if (part) after[name]![part] = value;
    else after[name] = value as Record<string, unknown>;
  }
  state = after as unknown as Duel;
  return { action, before, after: state };
});
/** Where the page waits for the server. */
const waits = (action: Action) => action.action === "spawn_token" || action.action === "set_view" || (action.action === "move" && action.zone === "STZ");

test.each(real.map((one, at) => [`${at} ${JSON.stringify(one.action)}`, one] as const))("shown before the answer: %s", (_, { action, before, after }) => {
  const copy = structuredClone(before);
  const shown = expected(before, action);
  expect(before).toEqual(copy);
  if (waits(action) || (action.action === "play" && before.view === "p1" && before.p2.hand.some(({ id }) => id === action.card))) expect(shown).toBeUndefined();
  else expect(shown).toEqual(after);
});

test("nothing is shown before the answer where the server may refuse or decide", () => {
  const { before } = real.find(({ action }) => action.action === "play" && action.zone === "MMZ")!;
  const card = before.p1.hand[0]!.id;
  const taken = structuredClone(before);
  taken.p1.monsters[2] = taken.p1.hand[1]!;
  expect(expected(taken, { action: "play", card, verb: "normal_summon", zone: "MMZ", slot: 2, player: "p1" })).toBeUndefined();
  expect(expected(before, { action: "play", card: "c999", verb: "to_gy" })).toBeUndefined();
  for (const action of ["flip_coin", "roll_die", "undo", "redo", "reset_duel", "clear_log"] as const) expect(expected(before, { action })).toBeUndefined();
  expect(expected(before, { action: "shuffle", player: "p1" })).toBeUndefined();
});
