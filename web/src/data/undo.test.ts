import { QueryClient } from "@tanstack/react-query";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { ConnectionError } from "../api/errors";
import { closeMessage, messageStore } from "../ui/say";
import type { CollectionChange } from "./collectionChange";
import { forgetUndo, savingEnded, savingStarted, setLastUndo, undoLast } from "./lastUndo";
import { fileRenamed } from "./renames";
import { rememberDone, type SameKind, sayDone, sayWithUndo, takeBackNow } from "./undo";

/** What the server was asked to undo, and what it refuses. */
let undone: string[] = [];
let refused: Record<string, [number, string]> = {};

const client = new QueryClient();
const change = (undo_id: string) => ({ undo_id }) as CollectionChange;
const moved = (count: number): SameKind => ({ kind: "moved", count, all: (all) => `Moved ${all} cards` });
const texts = () => messageStore.get().map(({ text }) => text);
const press = async (label: string) => {
  const message = messageStore.get().findLast(({ action }) => action?.label === label)!;
  message.action!.run();
  closeMessage(message.id);
  await vi.waitFor(() => expect(texts().some((text) => /undone/i.test(text))).toBe(true));
};

const none = () => undefined;

beforeEach(() => {
  undone = [];
  refused = {};
  vi.stubGlobal("location", { origin: "http://local.test" });
  vi.stubGlobal("fetch", async (request: Request) => {
    const { operation_id: id } = (await request.json()) as { operation_id: string };
    const no = refused[id];
    if (no) return Response.json({ error: { code: no[1], message: "Something is in the way" }, code: no[1] }, { status: no[0] });
    undone.push(id);
    return Response.json({ operation_id: `undo of ${id}` });
  });
});
afterEach(() => {
  for (const { id } of messageStore.get()) closeMessage(id);
  setLastUndo(none);
  forgetUndo(none);
  vi.unstubAllGlobals();
});

test("changes of the same kind share one message, and its Undo takes all of them back, the newest first", async () => {
  sayDone(client, "Moved 2 cards to A", change("a.json#1"), moved(2));
  sayDone(client, "Moved 3 cards to B", change("a.json#2"), moved(3));
  sayDone(client, "1 copy added", change("a.json#3"), { kind: "added", count: 1, all: (n) => `${n} added` });
  expect(texts()).toEqual(["Moved 5 cards", "1 copy added"]);
  closeMessage(messageStore.get()[1]!.id);
  await press("Undo");
  expect(undone).toEqual(["a.json#2", "a.json#1"]);
  expect(texts()).toEqual(["Undone: Moved 5 cards"]);
});

test("after the message is gone the next change starts a new one, and Undo last takes back one at a time", async () => {
  sayDone(client, "Moved 2 cards to A", change("a.json#1"), moved(2));
  closeMessage(messageStore.get()[0]!.id);
  sayDone(client, "Moved 3 cards to B", change("a.json#2"), moved(3));
  expect(texts()).toEqual(["Moved 3 cards to B"]);
  undoLast();
  undoLast();
  undoLast(); // there are only two
  await vi.waitFor(() => expect(texts()).toEqual(["Undone: Moved 3 cards to B", "Undone: Moved 2 cards to A"]));
  expect(undone).toEqual(["a.json#2", "a.json#1"]);
});

test("five changes that shared a message are taken back one by one once it is closed, and all together before", async () => {
  for (let one = 1; one <= 5; one++) sayDone(client, `Moved 1 card to ${one}`, change(`a.json#${one}`), moved(1));
  closeMessage(messageStore.get()[0]!.id);
  undoLast();
  await vi.waitFor(() => expect(texts()).toEqual(["Undone: Moved 1 card to 5"]));
  expect(undone).toEqual(["a.json#5"]);
  sayDone(client, "Moved 1 card to 6", change("a.json#6"), moved(1));
  sayDone(client, "Moved 1 card to 7", change("a.json#7"), moved(1));
  undoLast(); // the message is open: what its button does
  await vi.waitFor(() => expect(undone).toEqual(["a.json#5", "a.json#7", "a.json#6"]));
  undoLast();
  await vi.waitFor(() => expect(undone.at(-1)).toBe("a.json#4"));
});

test("while a change is being saved, undoing waits for it, and forgets it if it was not saved", async () => {
  sayDone(client, "Moved 1 card to A", change("a.json#1"), moved(1));
  closeMessage(messageStore.get()[0]!.id);
  savingStarted();
  undoLast();
  sayDone(client, "Moved 1 card to B", change("a.json#2"), moved(1));
  closeMessage(messageStore.get()[0]!.id);
  expect(undone).toEqual([]);
  savingEnded(true);
  await vi.waitFor(() => expect(undone).toEqual(["a.json#2"]));
  savingStarted();
  undoLast();
  savingEnded(false);
  await new Promise((resolve) => setTimeout(resolve, 10));
  expect(undone).toEqual(["a.json#2"]);
});

test("a change of several requests is one step", async () => {
  sayDone(client, "Removed 12,000 copies", { undo_ids: ["a.json#1", "a.json#2"] });
  await press("Undo");
  expect(undone).toEqual(["a.json#2", "a.json#1"]);
  expect(texts()).toEqual(["Undone: Removed 12,000 copies"]);
});

test("a change that was undone by its message is not the last one any more", async () => {
  sayDone(client, "Moved 2 cards to A", change("a.json#1"), moved(2));
  await press("Undo");
  undoLast();
  await Promise.resolve();
  expect(undone).toEqual(["a.json#1"]);
});

test("says how far it came if somebody changed the cards since", async () => {
  sayDone(client, "Moved 2 cards to A", change("a.json#1"), moved(2));
  sayDone(client, "Moved 3 cards to B", change("a.json#2"), moved(3));
  refused = { "a.json#1": [409, "conflict"] };
  await press("Undo");
  expect(texts()).toEqual(["1 of 2 changes undone. The rest cannot be undone: the cards were changed since. See History."]);
});

test("undone already is as good as undone", async () => {
  sayDone(client, "Moved 2 cards to A", change("a.json#1"), moved(2));
  refused = { "a.json#1": [409, "already_undone"] };
  await press("Undo");
  expect(texts()).toEqual(["Undone: Moved 2 cards to A"]);
});

test("a change can be undone after its collection got another name", async () => {
  rememberDone(client, ["old.json#1", "old.json#2", "co-7"]);
  fileRenamed("old.json", "new.json");
  fileRenamed("new.json", "newer.json");
  undoLast();
  await vi.waitFor(() => expect(undone).toEqual(["co-7", "newer.json#2", "newer.json#1"]));
  fileRenamed("newer.json", "old.json");
  rememberDone(client, ["old.json#3"]);
  undoLast();
  await vi.waitFor(() => expect(undone.at(-1)).toBe("old.json#3"));
});

test("the Undo of a deck says what it took back, and can be undone", async () => {
  sayDone(client, "Tide renamed", change("deck-1"));
  undoLast();
  await vi.waitFor(() => expect(texts()).toContain("Undone: Tide renamed"));
  messageStore.get().findLast(({ action }) => action?.label === "Redo")!.action!.run();
  await vi.waitFor(() => expect(undone).toEqual(["deck-1", "undo of deck-1"]));
  await vi.waitFor(() => expect(texts().at(-1)).toBe("Tide renamed"));
  undoLast();
  await vi.waitFor(() => expect(undone).toEqual(["deck-1", "undo of deck-1", "deck-1"]));
});

test("a lost answer to an Undo is not called a refusal, and trying again sends the same key", async () => {
  const keys: string[] = [];
  sayWithUndo(client, "Deleted Beta", ["collections"], async (once) => {
    keys.push(once["Idempotency-Key"]);
    if (keys.length === 1) throw new ConnectionError();
  });
  undoLast();
  await vi.waitFor(() => expect(texts().at(-1)).toBe("The connection broke off before the answer came. Trying again is safe: nothing is done twice."));
  messageStore.get().findLast(({ action }) => action?.label === "Try again")!.action!.run();
  await vi.waitFor(() => expect(texts().at(-1)).toBe("Undone: Deleted Beta"));
  expect(keys[1]).toBe(keys[0]);
});

test("what was taken back another way is not named by the shared message again", async () => {
  const removed: SameKind = { kind: "removed", count: 1, all: (all) => `${all} removed` };
  sayDone(client, "Dragon removed", change("a.json#1"), removed);
  sayDone(client, "Dragon removed", change("a.json#2"), removed);
  await takeBackNow(client, ["a.json#2"]); // a tap brought that copy back
  expect(texts()).toEqual(["1 removed"]);
  await press("Undo");
  expect(undone).toEqual(["a.json#2", "a.json#1"]);
});
