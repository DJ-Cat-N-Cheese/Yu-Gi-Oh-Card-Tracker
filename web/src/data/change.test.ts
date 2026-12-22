import { expect, test } from "vitest";

import { ApiError, ConnectionError } from "../api/errors";
import { explain, newKey } from "./change";

test("a refused change was not saved, and the reason is named", () => {
  const problem = explain(new ApiError(409, { detail: "The name is taken.", code: "conflict" }));
  expect(problem).toMatchObject({ saved: "no", text: "Not saved. The name is taken." });
  expect(explain(new ApiError(401, undefined))).toMatchObject({ saved: "no", text: "Not saved, because your session had ended." });
});

test("a lost answer and a failing server leave it open", () => {
  expect(explain(new ConnectionError())).toMatchObject({ saved: "unknown", text: expect.stringContaining("nothing is done twice") });
  for (const error of [new ApiError(500, undefined), new ApiError(409, { code: "outcome_unknown" }), new Error("x")]) {
    expect(explain(error)).toMatchObject({ saved: "unknown", text: expect.stringContaining("Look before you try again") });
  }
});

test("keys are long and never the same", () => {
  const keys = new Set(Array.from({ length: 100 }, newKey));
  expect(keys.size).toBe(100);
  for (const key of keys) expect(key).toMatch(/^[0-9a-f]{32}$/);
});
