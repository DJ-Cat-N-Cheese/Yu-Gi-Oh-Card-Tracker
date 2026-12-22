import { expect, test } from "vitest";

import type { Item } from "../../data/scan";
import { NOTHING_YET } from "./capture";
import { lampHint } from "./line";

const card = (id: string, ...open: string[]) => ({ id, open }) as unknown as Item;

test("the hint about the lamp ends with an answer about that very card", () => {
  const seen = { ...NOTHING_YET, lamp: "a" };
  const words = "Move the lamp to the side: the edition cannot be read";
  expect(lampHint(NOTHING_YET, [card("a", "edition")])).toBeUndefined();
  expect(lampHint(seen, [card("a", "edition"), card("b")])).toBe(words);
  expect(lampHint(seen, undefined)).toBe(words); // the list may come later than the news
  expect(lampHint(seen, [card("a", "rarity"), card("b", "edition")])).toBeUndefined();
});
