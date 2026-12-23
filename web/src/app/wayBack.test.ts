import { expect, test } from "vitest";

import { stepsBack } from "./wayBack";

const page = (path: string, visit = "now") => ({ key: path, path, to: path, title: path, asked: false, visit });

test("one press leads over all steps of the same page, and an unknown page is not guessed", () => {
  expect(stepsBack([page("/sets/A"), page("/cards/1")], 1, "/cards/1", "now")).toBe(1);
  expect(stepsBack([page("/sets/A"), page("/cards/1"), page("/cards/1"), page("/cards/1")], 3, "/cards/1", "now")).toBe(3);
  expect(stepsBack([page("/cards/1")], 0, "/cards/1", "now")).toBeUndefined();
  expect(stepsBack([page("/sets/A"), null, page("/cards/1")], 2, "/cards/1", "now")).toBeUndefined();
  expect(stepsBack([], 4, "/cards/1", "now")).toBeUndefined();
});

test("a page of an earlier or later visit in the same tab is not named", () => {
  expect(stepsBack([page("/sets", "later"), page("/cards/1")], 1, "/cards/1", "now")).toBeUndefined();
  expect(stepsBack([page("/sets", "later"), page("/cards/1"), page("/cards/1")], 2, "/cards/1", "now")).toBeUndefined();
});
