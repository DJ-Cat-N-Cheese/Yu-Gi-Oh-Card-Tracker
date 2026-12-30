import { QueryClient } from "@tanstack/react-query";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { collectionIsSaved, type Preferences, preferencesQuery, rememberChoice, sendBeforeLeaving } from "./preferences";

/** A server that keeps choices. `answer` holds back or breaks its answers. */
let stored: Preferences;
let sent: Preferences[];
let answer: (method: string) => Promise<void>;
let client: QueryClient;
const open = () => client.getQueryData(preferencesQuery.queryKey)?.collection;
const load = () => client.fetchQuery({ ...preferencesQuery, staleTime: 0, retry: false });
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

beforeEach(async () => {
  stored = { collection: "A.json", cards: {}, decks: {}, sets: {}, new_copies: {}, choices: {} };
  sent = [];
  answer = () => Promise.resolve();
  client = new QueryClient();
  client.setQueryData(["collections", "list"], ["A.json", "B.json", "C.json"]);
  vi.stubGlobal("location", { origin: "http://local.test" });
  vi.stubGlobal("fetch", async (request: Request) => {
    const body = request.method === "PATCH" ? ((await request.json()) as Preferences) : undefined;
    const now = { ...stored };
    await answer(request.method);
    if (!body) return json(now);
    sent.push(body);
    stored = { ...stored, ...body };
    return json(stored);
  });
  await load();
});
afterEach(() => vi.unstubAllGlobals());

test("a choice holds at once and goes to the server", async () => {
  rememberChoice(client, { collection: "B.json" });
  expect(open()).toBe("B.json");
  expect(client.getQueryData(preferencesQuery.queryKey)?.former_collections).toEqual(["A.json"]);
  await vi.waitFor(() => expect(sent).toEqual([{ collection: "B.json" }]));
});

test("a choice lost on the way holds after loading again, and is sent then", async () => {
  answer = (method) => (method === "PATCH" ? Promise.reject(new TypeError("lost")) : Promise.resolve());
  rememberChoice(client, { collection: "B.json" });
  await vi.waitFor(() => expect(open()).toBe("B.json"));
  await new Promise((done) => setTimeout(done, 20));
  answer = () => Promise.resolve();
  await load();
  expect(open()).toBe("B.json");
  await vi.waitFor(() => expect(stored.collection).toBe("B.json"));
});

test("an answer from before a choice does not take it back, also if the choice was saved meanwhile", async () => {
  let free!: () => void;
  answer = (method) => (method === "GET" ? new Promise((done) => { free = done; }) : Promise.resolve());
  const loading = load();
  await new Promise((done) => setTimeout(done, 10));
  rememberChoice(client, { collection: "C.json" });
  await vi.waitFor(() => expect(sent).toHaveLength(1));
  await new Promise((done) => setTimeout(done, 10));
  free();
  await loading;
  expect(open()).toBe("C.json");
});

test("of several choices the last one is saved last", async () => {
  rememberChoice(client, { collection: "B.json" });
  rememberChoice(client, { collection: "C.json" });
  await vi.waitFor(() => expect(stored.collection).toBe("C.json"));
  expect(open()).toBe("C.json");
});

test("a scan waits until the collection chosen here is saved", async () => {
  await collectionIsSaved(); // nothing was chosen
  answer = (method) => (method === "PATCH" ? Promise.reject(new TypeError("lost")) : Promise.resolve());
  rememberChoice(client, { collection: "B.json" });
  await expect(collectionIsSaved()).rejects.toThrow();
  answer = () => Promise.resolve();
  await collectionIsSaved();
  expect(stored.collection).toBe("B.json");
});

test("a choice that failed earlier is not sent when the page is left: another device may have chosen since", async () => {
  answer = (method) => (method === "PATCH" ? Promise.reject(new TypeError("lost")) : Promise.resolve());
  rememberChoice(client, { collection: "B.json" });
  await new Promise((done) => setTimeout(done, 20));
  answer = () => Promise.resolve();
  sendBeforeLeaving();
  await new Promise((done) => setTimeout(done, 20));
  expect(sent).toEqual([]);
  await load(); // the next answer of the server takes it along, as before
  await vi.waitFor(() => expect(sent).toHaveLength(1));
});

test("a choice that still waits for the one before it goes along when the page is left", async () => {
  let free!: () => void;
  answer = (method) => (method === "PATCH" ? new Promise((done) => { free = done; }) : Promise.resolve()); // no answer for now
  rememberChoice(client, { cards: { look: "tiles" } });
  rememberChoice(client, { choices: { "wall.pictures": "small" } });
  await new Promise((done) => setTimeout(done, 10));
  answer = () => Promise.resolve();
  sendBeforeLeaving();
  await vi.waitFor(() => expect(sent).toEqual([{ cards: { look: "tiles" }, decks: {}, sets: {}, new_copies: {}, choices: { "wall.pictures": "small" } }]));
  free(); // for the tests after this one
  await vi.waitFor(() => expect(sent).toHaveLength(3));
});
