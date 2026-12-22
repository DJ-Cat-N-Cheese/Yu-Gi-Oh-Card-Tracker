import { afterEach, expect, test, vi } from "vitest";

import { addressOf, api, take } from "./client";
import { ApiError } from "./errors";

const asked: Request[] = [];
const answer = (body: string | null, status = 200) => {
  asked.length = 0;
  vi.stubGlobal("location", { origin: "http://local.test" });
  vi.stubGlobal("fetch", async (request: Request) => {
    asked.push(request);
    return new Response(body, { status });
  });
};
afterEach(() => vi.unstubAllGlobals());

test("a name stays one part of the path, and only what is given is asked for", () => {
  expect(addressOf("/collections/{filename}/cards", { path: { filename: "A/B ?#.json" } })).toBe("/collections/A%2FB%20%3F%23.json/cards");
  expect(addressOf("/search", { query: { q: "a&b=ä", topics: ["x", "y"], limit: 0, all: false, none: undefined, nothing: null, empty: [] } }))
    .toBe("/search?q=a%26b%3D%C3%A4&topics=x&topics=y&limit=0&all=false");
});

test("a change is sent as JSON with the header that marks this app, and the headers of the call", async () => {
  answer('{"undone":true}');
  await expect(take(api.POST("/api/v1/undo", { body: { operation_id: "a" }, headers: { "Idempotency-Key": "key-1" } }))).resolves.toEqual({ undone: true });
  const [request] = asked;
  expect([request!.method, request!.url]).toEqual(["POST", "http://local.test/api/v1/undo"]);
  expect(Object.fromEntries(request!.headers)).toMatchObject({ "content-type": "application/json", "x-openyugi-client": "web", "idempotency-key": "key-1" });
  expect(await request!.json()).toEqual({ operation_id: "a" });
});

test("without a body nothing says that there is one", async () => {
  answer(null, 204);
  await expect(take(api.DELETE("/api/v1/session"))).resolves.toBeUndefined();
  expect(asked[0]!.headers.has("content-type")).toBe(false);
});

test("a refusal is thrown with its text, also when it is no JSON", async () => {
  answer('{"error":{"code":"not_found","message":"Not there"}}', 404);
  await expect(take(api.GET("/api/v1/session"))).rejects.toMatchObject({ status: 404 });
  answer("<html>Bad</html>", 400);
  await expect(take(api.GET("/api/v1/session"))).rejects.toBeInstanceOf(ApiError);
});
