import { expect, test } from "vitest";

import { isByScanner, isReadLater, type ReadItem } from "./late";

const item = (revision: number, person_revision?: number | null, state = "needs_review") => ({ revision, person_revision, state }) as ReadItem;

test("only a later reading of the scanner waits", () => {
  expect(isReadLater(item(3, 0), item(4, 0))).toBe(true);
  expect(isReadLater(item(3, 3), item(4, 3, "ready"))).toBe(true);
  expect(isReadLater(item(3, 0), item(4, 4))).toBe(false); // a person
  expect(isReadLater(item(3, 0), item(5, 4))).toBe(false); // a person, then the scanner
  expect(isReadLater(item(3, 0), item(3, 0))).toBe(false);
  expect(isReadLater(item(3), item(4))).toBe(false); // the server does not say
});
test("a card that is still being read shows its reading at once", () => {
  expect(isReadLater(item(1, 0, "reading"), item(2, 0))).toBe(false);
});
test("who changed it last", () => {
  expect([item(4, 0), item(4, 4), item(4)].map(isByScanner)).toEqual([true, false, false]);
});
