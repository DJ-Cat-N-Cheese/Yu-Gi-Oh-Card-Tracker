import { expect, test } from "vitest";

import type { CaptureMeta } from "./capture";
import { type Keep, type Kept, KEPT_FOR, Outbox } from "./outbox";

const meta = (id: string, sequence = 0): CaptureMeta => ({ capture_id: id, device_id: "d", sequence, trigger: "auto", rotation: 0 });
const fails = () => Promise.reject(new Error("no storage"));
const settled = () => new Promise((resolve) => setTimeout(resolve, 5));

/** What a browser keeps, also after its page is gone. */
function browser() {
  const kept = new Map<string, Kept>();
  const keep: Keep = {
    all: () => Promise.resolve([...kept.values()]),
    put: (one) => Promise.resolve(void kept.set(one.id, one)),
    delete: (id) => Promise.resolve(void kept.delete(id)),
  };
  return { kept, keep };
}

const PAGE = { onChange: () => undefined, onSent: () => undefined, onRefused: () => undefined };

function page(keep: Keep, sent: CaptureMeta[], online: boolean, told: string[] = []) {
  return new Outbox({
    send: (_, one) => {
      if (!online) return Promise.reject(new Error("lost"));
      sent.push(one);
      return Promise.resolve({ accepted: true, queue: 1 });
    },
    mayPass: () => true, after: () => undefined, keep,
    onKept: (_, { capture_id: id }) => told.push(id), onTooOld: (count) => told.push(`${count} too old`),
  });
}

test("a picture that was not sent is sent by the page that is loaded next, before any new one", async () => {
  const { kept, keep } = browser();
  const sent: CaptureMeta[] = [];
  const first = page(keep, sent, false);
  await settled();
  first.add(Promise.resolve(new Blob(["1"])), Promise.resolve({ condition: "Good", storage: "Box" }), meta("a"));
  first.add(Promise.resolve(new Blob(["2"])), new Promise(() => undefined), meta("b", 1));
  await settled();
  expect([...kept.keys()]).toEqual(["a", "b"]);

  const told: string[] = [];
  const next = page(keep, sent, true, told);
  next.add(Promise.resolve(new Blob(["3"])), Promise.resolve(undefined), meta("c"));
  await settled();
  expect(sent.map(({ capture_id: id, place }) => [id, place?.storage])).toEqual([["a", "Box"], ["b", undefined], ["c", undefined]]);
  expect(told).toEqual(["a", "b"]);
  expect(kept.size).toBe(0);
});

test("what arrived is kept no longer, also when it arrived before it was written down", async () => {
  const { kept, keep } = browser();
  const outbox = page(keep, [], true);
  outbox.add(Promise.resolve(new Blob(["1"])), Promise.resolve(undefined), meta("a"));
  await settled();
  expect(kept.size).toBe(0);
});

test("a picture that waited says for how many seconds, one that goes at once says nothing", async () => {
  const { kept, keep } = browser();
  kept.set("a", { id: "a", picture: new Blob(["1"]), meta: meta("a"), taken: Date.now() - 90_000 });
  const sent: CaptureMeta[] = [];
  const outbox = page(keep, sent, true);
  outbox.add(Promise.resolve(new Blob(["2"])), Promise.resolve(undefined), meta("b"));
  await settled();
  expect(sent.map(({ capture_id: id }) => id)).toEqual(["a", "b"]);
  expect(sent[0]!.waited).toBeGreaterThanOrEqual(90);
  expect(sent[0]!.waited).toBeLessThan(100);
  expect(sent[1]).not.toHaveProperty("waited");
});

test("a picture from more than a day ago is not sent, and that is said", async () => {
  const { kept, keep } = browser();
  kept.set("a", { id: "a", picture: new Blob(["1"]), meta: meta("a"), taken: Date.now() - KEPT_FOR - 1000 });
  const sent: CaptureMeta[] = [];
  const told: string[] = [];
  page(keep, sent, true, told);
  await settled();
  expect([sent, told, kept.size]).toEqual([[], ["1 too old"], 0]);
});

test("a browser that keeps nothing still sends", async () => {
  const sent: CaptureMeta[] = [];
  const outbox = page({ all: fails, put: fails, delete: fails }, sent, true);
  outbox.add(Promise.resolve(new Blob(["1"])), Promise.resolve(undefined), meta("a"));
  await settled();
  expect(sent).toHaveLength(1);
});

test("a kept picture that the server refuses for good is told", async () => {
  const { kept, keep } = browser();
  kept.set("a", { id: "a", picture: new Blob(["1"]), meta: meta("a"), taken: Date.now() });
  const told: string[] = [];
  const outbox = new Outbox({
    send: () => Promise.reject(new Error("too large")), mayPass: () => false, after: () => undefined, keep,
    onKeptRefused: () => told.push("refused"),
  });
  await settled();
  outbox.tell(PAGE);
  outbox.add(Promise.resolve(new Blob(["2"])), Promise.resolve(undefined), meta("b")); // a new one is told by its page
  await settled();
  expect([told, kept.size]).toEqual([["refused"], 0]);
});

test("a refusal that no page is there to show is said, also for a picture of this visit", async () => {
  const told: string[] = [];
  const outbox = new Outbox({
    send: () => Promise.reject(new Error("too large")), mayPass: () => false, after: () => undefined,
    onKeptRefused: () => told.push("refused"),
  });
  outbox.add(Promise.resolve(new Blob(["1"])), Promise.resolve(undefined), meta("a")); // the scan page was left
  await settled();
  expect([told, outbox.count]).toEqual([["refused"], 0]);
});

test("a storage that does not answer holds up new pictures only for a moment, and what it kept still goes", async () => {
  let answer: ((kept: Kept[]) => void) | undefined;
  const stuck = new Promise<Kept[]>((resolve) => (answer = resolve));
  const waits: (() => void)[] = [];
  const sent: CaptureMeta[] = [];
  const outbox = new Outbox({
    send: (_, one) => Promise.resolve(void sent.push(one)).then(() => ({ accepted: true, queue: 0 })),
    mayPass: () => true, after: (__, run) => void waits.push(run),
    keep: { all: () => stuck, put: () => Promise.resolve(), delete: () => Promise.resolve() },
  });
  outbox.add(Promise.resolve(new Blob(["1"])), Promise.resolve(undefined), meta("new"));
  await settled();
  expect(sent).toEqual([]);
  waits.shift()!();
  await settled();
  expect(sent.map(({ capture_id: id }) => id)).toEqual(["new"]);
  answer!([{ id: "old", picture: new Blob(["0"]), meta: meta("old"), taken: Date.now() }]);
  await settled();
  expect(sent.map(({ capture_id: id }) => id)).toEqual(["new", "old"]);
});
