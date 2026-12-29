import { expect, test } from "vitest";

import { ApiError, ConnectionError } from "../api/errors";
import { contentOf, failedText, hasFile, newKey, Tries } from "./tries";

const RESULT = new Headers({ "Idempotency-Replayed": "false" });
const taken = new ApiError(409, { detail: "The name is taken.", code: "conflict" }, RESULT);

function failOnce(error: unknown, input: unknown = "A") {
  const tries = new Tries<unknown>();
  const attempt = tries.attempt(input, undefined);
  return { tries, attempt, key: attempt.key, problem: tries.failed(attempt, error) };
}

test("a refused change was not saved, and the reason is named", () => {
  const { tries, key, problem } = failOnce(taken);
  expect(problem).toMatchObject({ saved: "no", text: "Not saved. The name is taken." });
  expect(tries.attempt("A", undefined).key).not.toBe(key);
  expect(failOnce(new ApiError(401, undefined)).problem).toMatchObject({ saved: "no", text: "Not saved, because your session had ended." });
});

test("a lost answer and a failing server leave it open", () => {
  for (const error of [new ConnectionError(), new ApiError(500, undefined), new Error("x")]) {
    const { tries, key, problem } = failOnce(error);
    expect(problem).toMatchObject({ saved: "unknown", look: false, text: expect.stringContaining("nothing is done twice") });
    expect(tries.attempt("A", undefined).key).toBe(key);
  }
});

test("a change the server still finishes is not called refused", () => {
  const { problem } = failOnce(new ApiError(503, { code: "operation_pending", detail: "It finishes by itself." }, RESULT));
  expect(problem).toMatchObject({ saved: "unknown", look: true, text: expect.stringContaining("It finishes by itself.") });
});

const full = (headers: Record<string, string>) => new ApiError(507, { code: "not_saved", detail: "There is no space left on the disk" }, new Headers(headers));

test("a full disk or a busy server: not saved, but nothing is known about an earlier try", () => {
  const result = full({ "Idempotency-Replayed": "false" });
  const own = full({ "X-OpenYuGi-Nothing-Saved": "true" });
  for (const error of [result, own]) expect(failOnce(error).problem).toMatchObject({ saved: "no", text: "Not saved. There is no space left on the disk" });
  expect(failOnce(full({})).problem.saved).toBe("unknown");
  const { tries } = failOnce(new ConnectionError());
  expect(tries.failed(tries.attempt("A", undefined), own).saved).toBe("unknown");
  expect(tries.failed(tries.attempt("A", undefined), result).saved).toBe("no"); // the server has looked for the key
});

test("a refusal on the way says nothing about the earlier try", () => {
  const { tries, key } = failOnce(new ConnectionError());
  for (const status of [401, 403, 408, 413, 429]) {
    expect(tries.failed(tries.attempt("A", undefined), new ApiError(status, undefined))).toMatchObject({ saved: "unknown", text: expect.stringContaining("not known yet") });
    expect(tries.attempt("A", undefined).key).toBe(key);
  }
  expect(tries.failed(tries.attempt("A", undefined), taken).saved).toBe("no"); // now it is the server's result for this key
  expect(tries.unknown()).toBeUndefined();
});

test("a key belongs to one content, and another change does not take the note away", () => {
  const { tries, key } = failOnce(new ConnectionError());
  const other = tries.attempt("B", undefined).key;
  expect(other).not.toBe(key);
  tries.settle("B");
  tries.failed(tries.attempt("C", undefined), taken);
  expect(tries.unknown()).toMatchObject({ input: "A" });
  expect(tries.attempt("A", undefined).key).toBe(key);
  tries.settle("A");
  expect(tries.unknown()).toBeUndefined();
});

test("when the server cannot say, somebody has to look", () => {
  const { problem } = failOnce(new ApiError(409, { code: "outcome_unknown" }, RESULT));
  expect(problem).toMatchObject({ saved: "unknown", look: true, text: expect.stringContaining("Look before") });
});

test("the same change is repeated as it was, with what the page showed then", () => {
  const tries = new Tries<{ add: number; expected_quantity: number }, string>();
  const first = tries.attempt({ add: 1, expected_quantity: 300 }, "with revision 1");
  tries.failed(first, new ConnectionError());
  // It was saved; the page has loaded it by now.
  expect(tries.attempt({ add: 1, expected_quantity: 301 }, "with revision 2")).toBe(first);
  expect(tries.attempt({ add: 2, expected_quantity: 301 }, "with revision 2").key).not.toBe(first.key);
});

test("a key that was used for another request is no reason to send it again", () => {
  const { problem } = failOnce(new ApiError(422, { code: "idempotency_key_reused" }));
  expect(problem).toMatchObject({ saved: "unknown", look: true });
});

test("a source that is away has saved nothing, a proxy cannot know that", () => {
  const away = { detail: "The source does not answer.", code: "http_503" };
  expect(failOnce(new ApiError(503, away, RESULT)).problem).toMatchObject({ saved: "no", text: "Not saved. The source does not answer." });
  expect(failOnce(new ApiError(503, away)).problem.saved).toBe("unknown");
  expect(failOnce(new ApiError(500, away, RESULT)).problem.saved).toBe("unknown");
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
  expect([photo, { a: [photo] }, form(file("a"))].every(hasFile)).toBe(true);
  expect([null, "a", { a: [1, null] }, new FormData()].some(hasFile)).toBe(false);
  expect(contentOf(photo)).toBe(contentOf(photo));
  expect(contentOf(photo)).not.toBe(contentOf(new Blob(["abd"])));
});

test("keys are long and never the same", () => {
  const keys = new Set(Array.from({ length: 100 }, newKey));
  expect(keys.size).toBe(100);
  for (const key of keys) expect(key).toMatch(/^[0-9a-f]{32}$/);
});

function textWhenStackIs(current: unknown, field?: string): string {
  const tries = new Tries();
  return tries.failed(tries.attempt("a", undefined), new ApiError(409, { detail: "Changed", code: "stack_changed", current, field } as never)).text;
}

test("a stack that changed meanwhile is said with its copies of now, and nobody is blamed", () => {
  expect(textWhenStackIs({ quantity: 3 })).toBe("Not saved. Now 3 copies. Try again.");
  expect(textWhenStackIs({ quantity: 1 })).toBe("Not saved. Now 1 copy. Try again.");
  expect(textWhenStackIs(null)).toBe("Not saved. Look at the copies there are now.");
  expect(textWhenStackIs({ quantity: 3 }, "operations.4")).toBe("Not saved. Changed"); // one of many: the server names the card
});

test("in a message too, a lost answer is not called a refusal", () => {
  expect(failedText(new ConnectionError(), "Not deleted")).toBe("The connection broke off before the answer came. Trying again is safe: nothing is done twice.");
  expect(failedText(taken, "Not deleted")).toBe("Not deleted. The name is taken.");
});

test("a refusal that sending the same again cannot change is final", () => {
  for (const code of ["name_taken", "validation_failed"]) expect(failOnce(new ApiError(409, { code, detail: "No." }, RESULT)).problem.final).toBe(true);
  expect(failOnce(new ApiError(409, { code: "conflict", field: "undo_id", detail: "No." }, RESULT)).problem.final).toBe(true); // a refused Undo
  expect(failOnce(new ApiError(409, { code: "conflict", detail: "No." }, RESULT)).problem.final).toBe(false);
});

test("a storage that is gone: the same request can never succeed, so nothing offers to repeat it", () => {
  const error = new ApiError(409, { detail: "This collection has no storage called Box A.", code: "storage_missing" }, RESULT);
  expect(failOnce(error).problem).toMatchObject({ saved: "no", conflict: true, text: "Not saved. This collection has no storage called Box A." });
});
