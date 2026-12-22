import { expect, test } from "vitest";

import { ApiError, ConnectionError } from "../api/errors";
import { contentOf, newKey, Tries } from "./tries";

const RESULT = new Headers({ "Idempotency-Replayed": "false" });
const taken = new ApiError(409, { detail: "The name is taken.", code: "conflict" }, RESULT);

function failOnce(error: unknown, input: unknown = "A") {
  const tries = new Tries<unknown>();
  const key = tries.keyFor(input);
  return { tries, key, problem: tries.failed(input, key, error) };
}

test("a refused change was not saved, and the reason is named", () => {
  const { tries, key, problem } = failOnce(taken);
  expect(problem).toMatchObject({ saved: "no", text: "Not saved. The name is taken." });
  expect(tries.keyFor("A")).not.toBe(key);
  expect(failOnce(new ApiError(401, undefined)).problem).toMatchObject({ saved: "no", text: "Not saved, because your session had ended." });
});

test("a lost answer and a failing server leave it open", () => {
  for (const error of [new ConnectionError(), new ApiError(500, undefined), new Error("x")]) {
    const { tries, key, problem } = failOnce(error);
    expect(problem).toMatchObject({ saved: "unknown", look: false, text: expect.stringContaining("nothing is done twice") });
    expect(tries.keyFor("A")).toBe(key);
  }
});

test("a refusal on the way says nothing about the earlier try", () => {
  const { tries, key } = failOnce(new ConnectionError());
  for (const status of [401, 403, 408, 413, 429]) {
    expect(tries.failed("A", tries.keyFor("A"), new ApiError(status, undefined))).toMatchObject({ saved: "unknown", text: expect.stringContaining("not known yet") });
    expect(tries.keyFor("A")).toBe(key);
  }
  expect(tries.failed("A", key, taken).saved).toBe("no"); // now it is the server's result for this key
  expect(tries.unknown()).toBeUndefined();
});

test("a key belongs to one content, and another change does not take the note away", () => {
  const { tries, key } = failOnce(new ConnectionError());
  const other = tries.keyFor("B");
  expect(other).not.toBe(key);
  tries.settle("B");
  tries.failed("C", tries.keyFor("C"), taken);
  expect(tries.unknown()).toMatchObject({ input: "A" });
  expect(tries.keyFor("A")).toBe(key);
  tries.settle("A");
  expect(tries.unknown()).toBeUndefined();
});

test("when the server cannot say, somebody has to look", () => {
  const { problem } = failOnce(new ApiError(409, { code: "outcome_unknown" }, RESULT));
  expect(problem).toMatchObject({ saved: "unknown", look: true, text: expect.stringContaining("Look before") });
});

const file = (name: string, text = "abc", lastModified = 1) => new File([text], name, { lastModified });

function form(chosen: File): FormData {
  const data = new FormData();
  data.set("file", chosen);
  return data;
}

test("files are part of the content", () => {
  const content = contentOf({ order: 1, file: file("a.pdf") });
  expect(contentOf({ order: 1, file: file("a.pdf") })).toBe(content); // chosen again
  for (const other of [file("b.pdf"), file("a.pdf", "abcd"), file("a.pdf", "abc", 2)]) expect(contentOf({ order: 1, file: other })).not.toBe(content);

  expect(contentOf(form(file("a.pdf")))).not.toBe(contentOf(form(file("b.pdf"))));
  const photo = new Blob(["abc"]);
  expect(contentOf(photo)).toBe(contentOf(photo));
  expect(contentOf(photo)).not.toBe(contentOf(new Blob(["abd"])));
});

test("keys are long and never the same", () => {
  const keys = new Set(Array.from({ length: 100 }, newKey));
  expect(keys.size).toBe(100);
  for (const key of keys) expect(key).toMatch(/^[0-9a-f]{32}$/);
});
