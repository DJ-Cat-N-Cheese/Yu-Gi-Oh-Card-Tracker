import { expect, test } from "vitest";

import { storageAfter } from "./chosenStorage";

test("a renamed storage is not a deleted one", () => {
  expect(storageAfter("Blue", ["Red", "Blue"], ["Red", "Green"])).toBe("Green");
  expect(storageAfter("Blue", ["Red", "Blue"], ["Red"])).toBeNull();
  expect(storageAfter("Blue", ["Red", "Blue"], ["Green", "Blue"])).toBe("Blue");
  expect(storageAfter("Blue", ["Blue", "Red"], ["Red", "Green"])).toBeNull(); // deleted, and a new one was made
});
