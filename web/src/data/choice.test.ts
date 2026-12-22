import { expect, test } from "vitest";

import { known } from "./choice";

test("a remembered choice holds only if the page still knows it", () => {
  expect(known("list", "tiles", ["tiles", "list"])).toBe("list");
  expect(known("wall", "tiles", ["tiles", "list"])).toBe("tiles");
  expect(known(undefined, "tiles")).toBe("tiles");
  expect(known(null, false)).toBe(false);
  expect(known("true", false)).toBe(false);
  expect(known(true, false)).toBe(true);
  expect(known(["language", "colour", 5], ["condition"], ["language", "condition"])).toEqual(["language"]);
  expect(known([], ["condition"])).toEqual([]);
  expect(known("language", ["condition"])).toEqual(["condition"]);
});
