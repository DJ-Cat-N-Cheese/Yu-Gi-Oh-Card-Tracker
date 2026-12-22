import { QueryClient } from "@tanstack/react-query";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { setLastUndo, undoLast } from "../../data/lastUndo";
import { closeMessage, messageStore } from "../../ui/say";
import type { Deck } from "./data";
import type { Cards } from "./deck";
import { DeckSession } from "./deckSession";

/** A server with one deck: revisions, If-Match, and an undo that takes back what a change put in or took out. */
let main: number[] = [];
let changes: { id: string; from: number[]; to: number[]; undoes?: string }[] = [];
let requests: string[] = [];
let answer: ((request: Request) => Promise<Response> | undefined) | undefined;
let last: string | undefined;

const revision = () => main.join("-");
const page = (undo_id: string | null = null) =>
  ({ folder: "main", filename: "Tide.ydk", main, extra: [], side: [], revision: revision(), undo_id, last_change: last ? { undo_id: last, summary: "", reason: null, at: 0, by: "Helper", by_key: true, source: "mcp", before: cards(...(changes.find(({ id }) => id === last)?.from ?? [1, 2])) } : null }) as unknown as Deck;
const minus = (cards: number[], gone: number[]) => gone.reduce((left, card) => (left.includes(card) ? left.toSpliced(left.lastIndexOf(card), 1) : left), cards);
async function serve(request: Request): Promise<Response> {
  requests.push(`${request.method} ${new URL(request.url).pathname.split("/").at(-1)}`);
  const special = answer?.(request);
  if (special) return special;
  if (request.method === "PUT") {
    if (request.headers.get("If-Match") !== `"${revision()}"`) return Response.json({ detail: "changed", code: "revision_changed", current: page() }, { status: 412 });
    const { main: to } = (await request.json()) as Cards;
    changes.push({ id: `deck-${changes.length}`, from: main, to: [...to] });
    main = [...to];
    last = changes.at(-1)!.id;
    return Response.json(page(last));
  }
  if (request.method === "POST") {
    const { operation_id: id } = (await request.json()) as { operation_id: string };
    const { from, to, undoes } = changes.find((change) => change.id === id)!;
    const come = minus(to, from);
    if (come.some((card) => !main.includes(card))) return Response.json({ detail: "The cards of Tide were changed since", code: "conflict" }, { status: 409 });
    main = [...minus(main, come), ...minus(from, to)];
    last = undoes; // an undo that is undone: its change stands again
    const undo = { id: `undo-${changes.length}`, from: to, to: from, undoes: id };
    changes.push(undo);
    return Response.json({ operation_id: undo.id });
  }
  return Response.json(page());
}

const texts = () => messageStore.get().map(({ text }) => text);
const cards = (...ids: number[]): Cards => ({ main: ids, extra: [], side: [] });
const start = () => {
  const session = new DeckSession(new QueryClient(), { folder: "main", filename: "Tide.ydk" }, page());
  session.sayWith((from, to) => `${from.main.join("")} to ${to.main.join("")}`);
  return { session, leave: session.attach(), shown: () => session.get().cards.main };
};
const settled = async (session: DeckSession) => {
  await vi.advanceTimersByTimeAsync(1000);
  expect(session.get()).toMatchObject({ unsaved: false, busy: false });
};

beforeEach(() => {
  vi.useFakeTimers();
  [main, changes, requests, answer, last] = [[1, 2], [], [], undefined, undefined];
  const kept = new Map<string, string>();
  vi.stubGlobal("localStorage", { getItem: (name: string) => kept.get(name) ?? null, setItem: (name: string, value: string) => kept.set(name, value) });
  vi.stubGlobal("location", { origin: "http://local.test" });
  vi.stubGlobal("fetch", serve);
});
afterEach(() => {
  setLastUndo(() => undefined);
  undoLast();
  for (const { id } of messageStore.get()) closeMessage(id);
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

test("presses on one card are one step and one request, another card is another", async () => {
  const { session, shown } = start();
  session.step(cards(1, 2, 3), "add 3");
  session.step(cards(1, 2, 3, 3), "add 3");
  session.step(cards(1, 2, 3, 3, 4), "add 4");
  expect(shown()).toEqual([1, 2, 3, 3, 4]);
  await settled(session);
  expect(changes.map(({ to }) => to)).toEqual([[1, 2, 3, 3], [1, 2, 3, 3, 4]]);
  session.undo();
  session.undo();
  expect(shown()).toEqual([1, 2]);
  await settled(session);
  expect(main).toEqual([1, 2]);
  expect(session.get().canUndo).toBe(false);
});

test("a step taken back before it was sent is never sent", async () => {
  const { session } = start();
  session.step(cards(1), "count 2");
  session.undo();
  await settled(session);
  expect(requests).toEqual([]);
});

test("two devices: both changes stay, and the later one says so", async () => {
  const { session, shown } = start();
  main = [1, 2, 9];
  session.step(cards(1, 2, 3), "add 3");
  await settled(session);
  expect(main).toEqual([1, 2, 9, 3]);
  expect(shown()).toEqual([1, 2, 9, 3]);
  expect(texts()).toEqual(["Also changed on another device"]);
  session.undo();
  await settled(session);
  expect(main).toEqual([1, 2, 9]);
});

test("a step that does not fit any more asks, and nothing is saved over the other one", async () => {
  const { session } = start();
  main = [1];
  session.step(cards(1), "count 2");
  await vi.advanceTimersByTimeAsync(1000);
  expect(session.get()).toMatchObject({ conflict: true, locked: true });
  expect(main).toEqual([1]);
  session.takeTheirs();
  expect(session.get()).toMatchObject({ conflict: false, unsaved: false, cards: cards(1) });

  main = [7];
  session.step(cards(), "count 1");
  await vi.advanceTimersByTimeAsync(1000);
  session.keepMine();
  await settled(session);
  expect(main).toEqual([]);
});

test("a deck that is gone elsewhere: nothing is made anew, and it is said", async () => {
  const { session, shown } = start();
  answer = (request) => (request.method === "PUT" ? Promise.resolve(Response.json({ detail: "gone", code: "revision_changed" }, { status: 412 })) : undefined);
  session.step(cards(1, 2, 3), "add 3");
  await vi.advanceTimersByTimeAsync(1000);
  expect(session.get()).toMatchObject({ unsaved: false, busy: false, conflict: false, canUndo: false });
  expect(shown()).toEqual([1, 2]);
  expect(texts()).toEqual(["Tide was deleted, moved or renamed elsewhere. Your last change was not saved."]);
});

test("what the server changed for this page is a step, also if the news of it come first", async () => {
  const { session, shown } = start();
  session.hold();
  changes.push({ id: "deck-0", from: main, to: [1, 2, 8] });
  [main, last] = [[1, 2, 8], "deck-0"];
  session.receive(page());
  expect(texts()).toEqual([]);
  session.adopt(page(), "Suggestion applied");
  session.receive(page());
  expect([shown(), texts(), session.get().canUndo]).toEqual([[1, 2, 8], ["Suggestion applied"], true]);
  session.undo();
  await settled(session);
  expect(main).toEqual([1, 2]);
});

test("the Undo of a message takes back what the message names", async () => {
  const { session } = start();
  const step = session.step(cards(1), "count 2")!;
  session.tell(step, "Two taken out");
  await settled(session);
  session.step(cards(1, 5), "count 5");
  await settled(session);
  const [message] = messageStore.get();
  expect(message!.text).toBe("Two taken out");
  message!.action!.run();
  await settled(session);
  expect(main.toSorted()).toEqual([1, 2, 5]);
});

test("what cannot be undone any more says so", async () => {
  const { session, shown } = start();
  session.step(cards(1, 2, 3), "add 3");
  await settled(session);
  main = [1, 2];
  session.receive(page());
  session.undo();
  await settled(session);
  expect(texts()).toContain("Cannot be undone, the cards were changed since. See History.");
  expect(shown()).toEqual([1, 2]);
});

test("after a reload Undo takes back the last change of the earlier visit", async () => {
  const before = start();
  before.session.step(cards(1, 2, 3), "add 3");
  await settled(before.session);
  before.leave();
  const { session, shown } = start();
  expect(session.get().canUndo).toBe(true);
  session.undo();
  await settled(session);
  expect(shown()).toEqual([1, 2]);
  expect(session.get().canUndo).toBe(false);
});

test("a change made elsewhere is only undone after a yes", async () => {
  const { session } = start();
  changes.push({ id: "deck-9", from: [1, 2], to: [1, 2, 8] });
  [main, last] = [[1, 2, 8], "deck-9"];
  session.receive(page());
  expect(texts()).toEqual(["This deck was changed on another device"]);
  session.undo();
  await settled(session);
  expect(requests).toEqual([]);
  expect(session.get()).toMatchObject({ cards: cards(1, 2, 8), asking: { text: "12 to 128", change: { by: "Helper" } } });
  session.leaveAsked();
  expect([session.get().asking, main]).toEqual([undefined, [1, 2, 8]]);
  session.undo();
  session.takeAsked();
  await settled(session);
  expect(main).toEqual([1, 2]);
  expect(texts()).toContain("Taken back: 12 to 128");
  session.redo();
  await settled(session);
  expect(main).toEqual([1, 2, 8]);
});

test("a change from elsewhere after a step from here is asked about first; once it is left, Undo takes back the step", async () => {
  const { session } = start();
  session.step(cards(1, 2, 3), "add 3");
  await settled(session);
  changes.push({ id: "deck-9", from: [1, 2, 3], to: [1, 2, 3, 8] });
  [main, last] = [[1, 2, 3, 8], "deck-9"];
  session.receive(page());
  session.undo();
  expect([session.get().asking?.change.undo_id, main]).toEqual(["deck-9", [1, 2, 3, 8]]);
  session.leaveAsked();
  session.undo();
  await settled(session);
  expect(main).toEqual([1, 2, 8]);
});

test("an earlier visit in another browser is asked about too", () => {
  changes.push({ id: "deck-far", from: [1], to: [1, 2] });
  last = "deck-far";
  const { session } = start();
  session.undo();
  expect(session.get().asking?.change.undo_id).toBe("deck-far");
});

test("a suggestion that is taken back can be applied again", async () => {
  const { session } = start();
  changes.push({ id: "deck-0", from: main, to: [1, 2, 8] });
  [main, last] = [[1, 2, 8], "deck-0"];
  session.hold();
  session.adopt(page(), "Suggestion applied");
  changes.push({ id: "undo-1", from: [1, 2, 8], to: [1, 2], undoes: "deck-0" });
  [main, last] = [[1, 2], undefined];
  session.hold();
  session.adoptBack(page(), "undo-1");
  expect(texts()).toEqual(["Taken back: 12 to 128"]);
  expect(session.get()).toMatchObject({ canUndo: false, canRedo: true });
  messageStore.get()[0]!.action!.run();
  await settled(session);
  expect([main, requests]).toEqual([[1, 2, 8], ["POST undo", "GET Tide.ydk"]]);
});

test("refused: the page shows what is saved, and Try again makes the step again", async () => {
  const { session, shown } = start();
  answer = () => Promise.resolve(Response.json({ detail: "The disk is full" }, { status: 400 }));
  session.step(cards(1, 2, 3), "add 3");
  await settled(session);
  expect(shown()).toEqual([1, 2]);
  expect(session.get().problem?.text).toContain("The disk is full");
  answer = undefined;
  session.again();
  await settled(session);
  expect(main).toEqual([1, 2, 3]);
  expect(session.get()).toMatchObject({ problem: undefined, canUndo: true });
});

test("a lost answer: nothing else is sent until the deck shows what became of it", async () => {
  const { session } = start();
  answer = (request) => {
    if (request.method !== "PUT") return undefined;
    answer = undefined;
    return serve(request).then(() => Response.json({}, { status: 500 }));
  };
  session.step(cards(1, 2, 3), "add 3");
  await vi.advanceTimersByTimeAsync(1000);
  expect(session.get()).toMatchObject({ locked: true });
  session.receive(page());
  await settled(session);
  expect(session.get()).toMatchObject({ locked: false, problem: undefined, canUndo: true });
  session.undo();
  await settled(session);
  expect(main).toEqual([1, 2]);
});

test("leaving the page saves at once, and Undo last still works", async () => {
  const { session, leave } = start();
  session.step(cards(1, 2, 3), "add 3");
  leave();
  await vi.advanceTimersByTimeAsync(10);
  expect(main).toEqual([1, 2, 3]);
  undoLast();
  await settled(session);
  expect(main).toEqual([1, 2]);
  expect(texts()).toEqual(["Taken back: 12 to 123"]);
});

test("redo makes the step again", async () => {
  const { session } = start();
  session.step(cards(1, 2, 3), "add 3");
  await settled(session);
  session.undo();
  await settled(session);
  session.redo();
  await settled(session);
  expect(main).toEqual([1, 2, 3]);
  expect(requests.filter((one) => one === "POST undo")).toHaveLength(2); // the server knows it is the same change again
  expect(texts()).toEqual(["Done again: 12 to 123"]);
  expect(session.get()).toMatchObject({ canUndo: true, canRedo: false });
  session.undo();
  await settled(session);
  expect(main).toEqual([1, 2]);
});

test("undo and redo pressed at once, also of a step that was never sent", async () => {
  const { session } = start();
  session.step(cards(1, 2, 3), "add 3");
  session.undo();
  session.redo();
  await settled(session);
  expect([main, requests.length]).toEqual([[1, 2, 3], 1]);
  session.undo();
  session.redo();
  session.undo();
  await settled(session);
  expect(main).toEqual([1, 2]);
  expect(session.get()).toMatchObject({ canUndo: false, canRedo: true });
});

test("an undo that is refused is there again to be undone", async () => {
  const { session, shown } = start();
  session.step(cards(1, 2, 3), "add 3");
  await settled(session);
  answer = () => Promise.resolve(Response.json({ detail: "The disk is full" }, { status: 400 }));
  session.undo();
  await settled(session);
  expect([shown(), texts(), session.get().canUndo, session.get().canRedo]).toEqual([[1, 2, 3], [], true, false]);
  answer = undefined;
  session.again();
  await settled(session);
  expect(main).toEqual([1, 2]);
});
