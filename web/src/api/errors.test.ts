import { expect, test } from "vitest";

import { take } from "./client";
import { ApiError, ConnectionError, messageOf } from "./errors";

const answer = (status: number, error?: unknown, headers = {}) =>
  Promise.resolve({ error, response: new Response(null, { status, headers }) });

test("an error answer is thrown with its code, field and waiting time", async () => {
  const body = { detail: "Too many attempts", code: "too_many_attempts", field: "password" };
  const error = await take(answer(429, body, { "Retry-After": "30" })).catch((thrown: unknown) => thrown);
  expect(error).toBeInstanceOf(ApiError);
  expect(error).toMatchObject({ status: 429, message: "Too many attempts", code: "too_many_attempts", field: "password", retryAfter: 30 });
});

test("every form of detail becomes a sentence", () => {
  const issue = { loc: ["body", "name"], msg: "Name is too long", type: "x" };
  expect(new ApiError(422, { detail: [issue] }).message).toBe("Name is too long");
  expect(new ApiError(409, { detail: { message: "Does not add up" }, problems: ["One is missing"] })).toMatchObject({
    message: "Does not add up",
    problems: ["One is missing"],
  });
  expect(new ApiError(500, undefined)).toMatchObject({ message: "The server answered with error 500.", code: "http_500" });
});

test("an answer that is not JSON is still an ApiError", async () => {
  await expect(take(answer(413, "<html>too large</html>"))).rejects.toMatchObject({ status: 413, code: "http_413" });
});

test("an error from the program itself is not shown", () => {
  expect(messageOf(new TypeError("x is undefined"))).toBe("Something went wrong.");
  expect(messageOf(new ConnectionError())).toBe("OpenYuGi cannot be reached.");
});
