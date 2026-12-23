import { expect, test } from "vitest";

import { stepsBack } from "./wayBack";

const page = (path: string) => ({ key: path, path, to: path, title: path, asked: false });

test("one press leads over all steps of the same page, and an unknown page is not guessed", () => {
  expect(stepsBack([page("/sets/A"), page("/cards/1")], 1, "/cards/1")).toBe(1);
  expect(stepsBack([page("/sets/A"), page("/cards/1"), page("/cards/1"), page("/cards/1")], 3, "/cards/1")).toBe(3);
  expect(stepsBack([page("/cards/1")], 0, "/cards/1")).toBeUndefined();
  expect(stepsBack([page("/sets/A"), null, page("/cards/1")], 2, "/cards/1")).toBeUndefined();
  expect(stepsBack([], 4, "/cards/1")).toBeUndefined();
});
