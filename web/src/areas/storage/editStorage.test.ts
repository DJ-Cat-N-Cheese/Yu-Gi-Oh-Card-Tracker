import { expect, test } from "vitest";

import type { Storage } from "../../data/storages";
import { changesOf, type Form, mergedSections } from "./editStorage";

const BOX = { name: "Staples", type: "Box", description: null, layout_type: "box", dividers: ["Traps", "Spells"], pages: null, rows: null, cols: null } as unknown as Storage;
const form: Form = { name: "Staples", type: "Box", description: "", layout_type: "box", dividers: ["Traps", "Spells"], pages: null, rows: null, cols: null };

test("only what was changed here is sent", () => {
  expect(changesOf(BOX, form, {}, undefined)).toEqual({});
  expect(changesOf({ ...BOX, layout_type: null, dividers: null } as unknown as Storage, { ...form, layout_type: "none", dividers: [] }, {}, undefined)).toEqual({});
  expect(changesOf(BOX, { ...form, name: "Best" }, {}, null)).toEqual({ name: "Best", image_path: null });
  expect(changesOf(BOX, { ...form, dividers: ["Hand traps", "Spells"] }, { Traps: "Hand traps" }, undefined)).toEqual({
    layout_type: "box", pages: null, rows: null, cols: null, dividers: ["Hand traps", "Spells"], renamed_dividers: { Traps: "Hand traps" },
  });
});

test("sections that another device added come in, those it removed go, and the own changes stay", () => {
  const mine = [{ id: "1", name: "Hand traps", was: "Traps" }, { id: "2", name: "Spells", was: "Spells" }, { id: "3", name: "Mine" }];
  expect(mergedSections(mine, ["Traps", "Spells"], ["Traps", "Theirs", "Mine"]).map(({ name }) => name)).toEqual(["Hand traps", "Mine", "Theirs"]);
});
