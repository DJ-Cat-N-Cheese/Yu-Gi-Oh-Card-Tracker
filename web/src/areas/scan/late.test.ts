import { expect, test } from "vitest";

import { isByScanner, isReadLater, type ReadItem } from "./late";

const item = (revision: number, person_revision: number, state: ReadItem["state"] = "needs_review"): ReadItem => ({ revision, person_revision, state });

test("only a later reading of the scanner waits", () => {
  expect(isReadLater(item(3, 0), item(4, 0))).toBe(true);
  expect(isReadLater(item(3, 3), item(4, 3, "ready"))).toBe(true);
  expect(isReadLater(item(3, 0), item(4, 4))).toBe(false); // a person
  expect(isReadLater(item(3, 0), item(5, 4))).toBe(false); // a person, then the scanner
  expect(isReadLater(item(3, 0), item(3, 0))).toBe(false);
});
test("a card that is still being read shows its reading at once", () => {
  expect(isReadLater(item(1, 0, "reading"), item(2, 0))).toBe(false);
});
test("who changed it last", () => {
  expect([item(4, 0), item(4, 4)].map(isByScanner)).toEqual([true, false]);
});
