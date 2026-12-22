import { QueryClient, QueryObserver } from "@tanstack/react-query";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { closeMessage, messageStore } from "../ui/say";
import { savingNow } from "./lastUndo";
import { sessionQuery, undoHere } from "./scan";

/** What the server has, the newest first, and what it was asked to take back. */
let steps: string[] = [];
let undone: string[] = [];
let isDown = false;
let client = new QueryClient();
let leave = () => undefined as void;

beforeEach(async () => {
  steps = ["answered"];
  undone = [];
  isDown = false;
  vi.stubGlobal("location", { origin: "http://local.test" });
  vi.stubGlobal("fetch", async (request: Request) => {
    if (isDown) return Response.json({ error: { code: "internal", message: "Out of order" } }, { status: 500 });
    if (request.method === "GET") return Response.json({ undo: steps.map((id) => ({ id, scope: "review", summary: id, possible: true })) });
    const { id } = (await request.json()) as { id: string };
    undone.push(id);
    steps = steps.filter((one) => one !== id);
    return Response.json({ id });
  });
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  leave = new QueryObserver(client, sessionQuery).subscribe(() => undefined);
  await vi.waitFor(() => expect(client.getQueryData(sessionQuery.queryKey)?.undo).toHaveLength(1));
});
afterEach(() => {
  leave();
  for (const { id } of messageStore.get()) closeMessage(id);
  vi.unstubAllGlobals();
});

test("Undo takes back what was just done, also while the page still shows the step before", async () => {
  steps = ["discarded", "answered"]; // saved, and not loaded yet
  undoHere(client, "review");
  undoHere(client, "review"); // a double click is one Undo
  await vi.waitFor(() => expect(undone).toEqual(["discarded"]));
  await vi.waitFor(() => expect(messageStore.get().map(({ text }) => text)).toEqual(["Undone: discarded"]));
});

test("Undo waits for a change that is being saved, and does nothing if it is not saved", async () => {
  let answer = { yes: () => undefined as void, no: () => undefined as void };
  const save = () => savingNow(new Promise<void>((resolve, reject) => { answer = { yes: resolve, no: () => reject(new Error("no")) }; }));
  const refused = save();
  undoHere(client, "review");
  answer.no();
  await expect(refused).rejects.toThrow("no");
  await new Promise((resolve) => setTimeout(resolve, 20));
  expect(undone).toEqual([]);
  const saved = save();
  undoHere(client, "review");
  await new Promise((resolve) => setTimeout(resolve, 20));
  expect(undone).toEqual([]);
  steps = ["discarded", "answered"];
  answer.yes();
  await saved;
  await vi.waitFor(() => expect(undone).toEqual(["discarded"]));
});

test("Undo takes nothing back if it cannot find out what the last step is", async () => {
  isDown = true;
  undoHere(client, "review");
  await vi.waitFor(() => expect(messageStore.get().map(({ text }) => text)).toEqual([expect.stringMatching(/^Not undone\. /)]));
  expect(undone).toEqual([]);
  isDown = false;
  steps = ["discarded", "answered"];
  undoHere(client, "review");
  await vi.waitFor(() => expect(undone).toEqual(["discarded"]));
});
