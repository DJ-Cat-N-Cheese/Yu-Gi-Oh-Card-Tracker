import { expect, test } from "vitest";

import { inputOf, newLine, sourcesFor, type Stack, takeFrom, totalOf } from "./formLines";

const stack = (quantity: number, storage: string | null): Stack => ({ quantity, storage, condition: "Near Mint", language: "EN", first_edition: false, position: null });

test("sold copies leave the chosen stack first", () => {
  const stacks = [stack(2, "Box"), stack(3, null)];
  expect(takeFrom(stacks, 1, 4)).toEqual([stack(3, null), stack(1, "Box")]);
  expect(takeFrom(stacks, 0, 1)).toEqual([stack(1, "Box")]);
  expect(takeFrom(stacks, 0, 6)).toBeUndefined();
});

test("copies nobody recorded a purchase for are sold with an unknown cost", () => {
  expect(sourcesFor({ kind: "oldest" }, 3, 2)).toEqual({ sources: undefined, unknown: 1 });
  expect(sourcesFor({ kind: "oldest" }, 2, 2)).toEqual({ sources: undefined, unknown: undefined });
  expect(sourcesFor({ kind: "unknown" }, 2, 5)).toEqual({ sources: undefined, unknown: 2 });
  expect(sourcesFor({ kind: "lot", lot: "t:1" }, 2, 5)).toEqual({ sources: [{ lot: "t:1", quantity: 2 }], unknown: undefined });
});

test("a price nobody entered is sent as unknown and makes the sum unknown", () => {
  const line = { ...newLine(), label: "Sleeves" };
  expect(inputOf(line, "expense")).toMatchObject({ amount: null, quantity: 1 });
  expect(inputOf({ ...line, cents: 0 }, "expense").amount).toBe("0.00");
  expect(totalOf([line, { ...line, cents: 5 }])).toBeNull();
  expect(totalOf([{ ...line, cents: 10 }, { ...line, cents: 5 }])).toBe(15);
});
