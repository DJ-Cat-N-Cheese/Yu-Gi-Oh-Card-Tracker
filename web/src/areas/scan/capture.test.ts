import { beforeEach, expect, test, vi } from "vitest";

import { Capturer, type CaptureMeta, type CaptureState, type View } from "./capture";
import { HEIGHT, WIDTH } from "./follow";
import { MOST, Outbox } from "./outbox";

vi.setConfig({ testTimeout: 30_000 }); // nothing waits for real time, but minutes of pictures are computed: 5 s are too few on a busy machine

const CARDS = Array.from({ length: 6 }, (_, at) => at + 1).map((card) => Float64Array.from({ length: WIDTH * HEIGHT }, (_, at) => {
  const x = at % WIDTH;
  const y = Math.floor(at / WIDTH);
  return 120 + 60 * Math.sin(x * (0.1 + 0.07 * card)) * Math.cos(y * (0.05 + 0.04 * card));
}));

let sent: CaptureMeta[];
/** The names as they went out. In `sent` they are without what is the capturer's own. */
let named: string[];
const ownless = ({ placement }: CaptureMeta) => placement?.replace(/^\w+\.(?=\d+\.)/, "");
let answers: (Error | { accepted: boolean; reason?: "queue_full" | "paused"; queue: number; item_id?: string })[];
let states: CaptureState[];
let freed: number;
let missed: number;
let frames: Blob[];
let later: { at: number; run: () => void }[];
let outbox: Outbox;
let cut: boolean;
let now: number;
let capturer: Capturer;
const mayPass = (error: unknown) => (error as Error).message === "lost";
let place: () => Promise<CaptureMeta["place"]>;

beforeEach(() => {
  [sent, named, frames, answers, states, later, freed, missed, now, cut] = [[], [], [], [], [], [], 0, 0, 0, false];
  place = () => Promise.resolve({ condition: "Near Mint", storage: "Box" });
  outbox = new Outbox({
    send: (picture, meta) => {
      if (cut) return Promise.reject(new Error("lost"));
      const placement = ownless(meta);
      sent.push({ ...meta, ...(placement && { placement }) });
      if (meta.placement) named.push(meta.placement);
      frames.push(picture);
      const answer = answers.shift() ?? { accepted: true, queue: 1 };
      return answer instanceof Error ? Promise.reject(answer) : Promise.resolve(answer);
    },
    mayPass, after: (seconds, run) => later.push({ at: now + seconds, run }),
  });
  // One picture of a card at a time, so that each test sees which one goes out. Several: see "a slow answer".
  start(1);
});

function start(unasked?: number, isRead = true): void {
  let id = 0;
  capturer = new Capturer({
    outbox, mayPass, isRead: () => isRead, onMissed: () => missed++,
    ask: vi.fn((capture_id: string) => Promise.resolve({ capture_id, state: "done" as const })),
    place: () => place(),
    newId: () => `c${++id}`,
    device: "d",
    onChange: (state) => states.push(state),
  }, unasked);
  capturer.open();
}

/** The camera shows this card for so many pictures. */
async function show(card: number, pictures = 6, between = 0.066, all = CARDS, taken = card): Promise<void> {
  const view: View = {
    gray: all[card]!, sharp: () => (taken === card ? 1 : 2),
    shot: () => ({ jpeg: () => Promise.resolve(new Blob([`${taken}`])), free: () => freed++ }),
  };
  for (let i = 0; i < pictures; i++) {
    now += between;
    capturer.look(view, now);
    for (const one of later.splice(0)) {
      if (one.at <= now) one.run();
      else later.push(one);
    }
    await new Promise((resolve) => setTimeout(resolve));
  }
}
const done = (id: string, more = false) => capturer.heard({ capture_id: id, state: "done", more }, now);

test("one picture for each card that is put down", async () => {
  await show(0);
  expect(sent).toHaveLength(1);
  expect(sent[0]).toMatchObject({ capture_id: "c1", trigger: "auto", placement: "1.1" });
  expect(sent[0]).not.toHaveProperty("covered"); // unknown, never 0
  done("c1");
  await show(0, 30);
  expect(sent).toHaveLength(1);
  await show(1);
  expect(sent[1]).toMatchObject({ placement: "1.2", covered: 1 });
});

test("another picture only when the server wants one", async () => {
  await show(0);
  done("c1", true);
  await show(0, 30);
  expect(sent.map(({ placement }) => placement)).toEqual(["1.1", "1.1"]);
});

test("the next card does not wait for the answer about the one before", async () => {
  await show(0);
  await show(1);
  expect(sent.map(({ placement }) => placement)).toEqual(["1.1", "1.2"]);
  done("c1", true); // late, and about the earlier card: no picture of the new one for it
  expect(states.at(-1)!.reading).toBe(true);
});

test("a card that goes before the answer about its only picture gets a later one: the hand was perhaps still there", async () => {
  start();
  await show(0, 13);
  expect(sent).toHaveLength(1);
  await show(1);
  expect(sent.map(({ placement }) => placement)).toEqual(["1.1", "1.1", "1.2"]);
  expect(sent[1]!.at! - sent[0]!.at!).toBeGreaterThan(0.25);
});

test("a slow answer costs no good picture: up to four go out by themselves, until one is enough", async () => {
  start();
  await show(0, 100);
  expect(sent).toHaveLength(4);
  const times = sent.map(({ at }) => at!);
  expect(Math.min(...times.slice(1).map((at, i) => at - times[i]!))).toBeGreaterThanOrEqual(0.8);
  await show(1, 20);
  expect(sent).toHaveLength(6);
  capturer.heard({ capture_id: "c5", state: "done", accepted: true, item_id: "i", more: false }, now); // about the first of the two
  await show(1, 60);
  expect(sent).toHaveLength(6);
  expect(states.at(-1)!.reading).toBe(false);
});

test("while reading is paused one picture of each card has to do", async () => {
  start(undefined, false);
  await show(0, 60);
  await show(1, 60);
  await show(2, 60);
  expect(new Set(sent.map(({ placement }) => placement)).size).toBe(3);
  expect(sent).toHaveLength(3);
});

test("a picture that did not arrive is sent again as the same one", async () => {
  answers = [new Error("lost"), new Error("lost"), { accepted: true, queue: 1 }];
  await show(0);
  expect(states.at(-1)!.stuck).toBe("connection");
  await show(0, 60);
  expect(sent.map(({ capture_id: id }) => id)).toEqual(["c1", "c1", "c1"]);
  expect(states.at(-1)!.stuck).toBeUndefined();
});

test("a full queue and a pause are waited for: the card was laid down before", async () => {
  answers = [{ accepted: false, reason: "queue_full", queue: 8 }];
  await show(0);
  expect(states.at(-1)!.stuck).toBe("queue_full");
  await show(0, 20);
  expect(sent.map(({ capture_id: id }) => id)).toEqual(["c1", "c1"]);
  done("c1");
  answers = [{ accepted: false, reason: "paused", queue: 0 }];
  await show(1);
  expect(states.at(-1)).toMatchObject({ stuck: "paused", waiting: 1 });
  capturer.resume();
  await show(1, 1);
  expect(sent.map(({ capture_id: id }) => id)).toEqual(["c1", "c1", "c2", "c2"]);
  expect(states.at(-1)).toMatchObject({ stuck: undefined, waiting: 0 });
});

test("cards laid down while the line is cut all arrive when it is back, in their order and once", async () => {
  cut = true;
  for (const card of [0, 1, 2, 3]) await show(card, 30);
  expect(sent).toHaveLength(0);
  expect(states.at(-1)).toMatchObject({ stuck: "connection", waiting: 4 });
  cut = false;
  await show(3, 160);
  expect(sent.map(({ placement }) => placement)).toEqual(["1.1", "1.2", "1.3", "1.4"]);
  expect(missed).toBe(0);
});

test("a card every 1.2 seconds while each upload takes 2.5: none is lost", async () => {
  const slow: (() => void)[] = [];
  const reached: (string | undefined)[] = [];
  const line = new Outbox({
    send: (_, meta) => new Promise((resolve) => slow.push(() => { reached.push(ownless(meta)); resolve({ accepted: true, queue: 1 }); })),
    mayPass: () => true, after: () => undefined,
  });
  capturer = new Capturer({ outbox: line, mayPass: () => true, onMissed: () => missed++, ask: (id) => Promise.resolve({ capture_id: id, state: "waiting" }), place, newId: () => `s${Math.random()}`, device: "d", onChange: () => undefined });
  capturer.open();
  for (let i = 0; i < 6; i++) {
    await show(i, 18);
    if (i % 2) slow.shift()?.();
  }
  while (line.count > 0) {
    slow.shift()?.();
    await new Promise((resolve) => setTimeout(resolve));
  }
  expect(reached).toEqual([1, 2, 3, 4, 5, 6].map((card) => `1.${card}`));
  expect(missed).toBe(0);
});

test.each([0.066, 0.2, 0.4])("a slow phone that looks every %s seconds loses no card, and sends each once", async (between) => {
  for (let i = 0; i < 6; i++) {
    await show(i, Math.max(4, Math.round(1.6 / between)), between); // a card every 1.6 seconds
    done(`c${i + 1}`);
  }
  await show(5, 3, between);
  expect(sent.map(({ placement }) => placement)).toEqual([1, 2, 3, 4, 5, 6].map((card) => `1.${card}`));
  expect(missed).toBe(0);
});

test(`at ${MOST} waiting pictures none is taken, and every card without one is said`, async () => {
  cut = true;
  for (let i = 0; i < MOST + 2; i++) await show(i % 4);
  expect(states.at(-1)).toMatchObject({ waiting: MOST, full: true });
  expect(missed).toBe(1); // the last card still lies there: there may be room in time
  cut = false;
  await show((MOST + 1) % 4, 200);
  expect(states.at(-1)).toMatchObject({ waiting: 0, full: false });
  expect(sent).toHaveLength(MOST + 1);
  expect(missed).toBe(1);
});

test("a card that was not readable is said, also after the next one was laid down; nothing lying there is not", async () => {
  const about = (id: string, reason: string) => capturer.heard({ capture_id: id, state: "done", accepted: false, reason }, now);
  await show(0);
  await show(1);
  about("c1", "blurry");
  expect(missed).toBe(1);
  await show(2);
  about("c2", "no_card");
  expect(missed).toBe(1);
  capturer.heard({ capture_id: "c3", state: "unread" }, now); // it waits among the pictures
  await show(3);
  expect(missed).toBe(1);
});

test("the card that was being looked at when the page is left is sent all the same", async () => {
  await show(0);
  done("c1");
  await show(1, 5);
  capturer.open()();
  await new Promise((resolve) => setTimeout(resolve));
  expect(sent.map(({ placement }) => placement)).toEqual(["1.1", "1.2"]);
});

test("without hands-free only the button takes pictures", async () => {
  capturer.setUp(false, 0);
  await show(0, 20);
  expect(sent).toHaveLength(0);
  capturer.press();
  await show(0, 2); // the look after it has to show the same card
  expect(sent[0]).toMatchObject({ trigger: "button", placement: "1.1" });
});

test("after a restart names of placements are new, and no picture stays in memory", async () => {
  await show(0);
  done("c1", true);
  capturer.restart();
  await show(0);
  expect(sent[1]!.placement).toBe("2.1");
  expect(sent[1]).not.toHaveProperty("covered");
  done("c2");
  const before = freed;
  await show(0, 5);
  expect(freed).toBe(before);
});

test("news that got lost is asked for", async () => {
  await show(0);
  await show(0, 130);
  expect(states.at(-1)!.reading).toBe(false);
  expect(sent).toHaveLength(1);
});

test("a pause is no reason to count the card that lies there again", async () => {
  await show(0);
  done("c1");
  capturer.resume();
  await show(0, 20);
  expect(sent).toHaveLength(1);
});

test("a picture that is refused for good is said, until one is taken", async () => {
  answers = [new Error("too large")];
  await show(0);
  expect(states.at(-1)?.stuck).toBe("refused");
  now += 1;
  await show(0);
  expect(sent.length).toBeGreaterThan(1);
  expect(states.at(-1)?.stuck).toBeUndefined();
});

test("a picture is taken at once, but sent only when it is known where its card goes", async () => {
  const saved: { tell?: (place: CaptureMeta["place"]) => void } = {};
  const promise = new Promise<CaptureMeta["place"]>((resolve) => (saved.tell = resolve));
  place = () => promise;
  await show(0, 30);
  expect(sent).toHaveLength(0);
  await show(1, 3); // the next card lies there already, and the first one is not lost
  saved.tell!({ condition: "Good", storage: "New Box" });
  place = () => Promise.resolve({ condition: "Mint", storage: null });
  await show(1);
  expect(sent.map(({ place: at }) => at)).toEqual([{ condition: "Good", storage: "New Box" }, { condition: "Mint", storage: null }]);
});

test("a picture of the next card never goes out under the name of the one before", async () => {
  const seen: { meta: CaptureMeta; card: number }[] = [];
  const shows = new Map<Blob, number>(); // reading a blob takes real time
  const picture = (card: number) => {
    const blob = new Blob(["x"]);
    shows.set(blob, card);
    return blob;
  };
  const outboxes = new Outbox({ send: (blob, meta) => { seen.push({ meta, card: shows.get(blob)! }); return Promise.resolve({ accepted: true, queue: 1 }); }, mayPass, after: () => undefined });
  let id = 0;
  const own = new Capturer({
    outbox: outboxes, mayPass, onMissed: () => missed++, ask: () => new Promise(() => {}), place: () => Promise.resolve(undefined), newId: () => `n${++id}`, device: "d", onChange: () => undefined,
  });
  own.open();
  const look = async (card: number, pictures: number) => {
    for (let i = 0; i < pictures; i++) {
      now += 0.13; // a slow phone
      own.look({ gray: CARDS[card]!, sharp: () => card + 1, shot: () => ({ jpeg: () => Promise.resolve(picture(card)), free: () => undefined }) }, now);
      await new Promise((resolve) => setTimeout(resolve));
      // The first card cannot be read: another picture of it is always wanted.
      for (const { meta } of seen.filter(({ card: one }) => one === 0)) own.heard({ capture_id: meta.capture_id, state: "done", accepted: false, reason: "blurry", more: true, after: 0 }, now);
    }
  };
  await look(0, 12);
  await look(1, 2);
  own.press();
  await look(1, 8);
  expect(new Set(seen.map(({ meta, card }) => `${card} as ${ownless(meta)}`))).toEqual(new Set(["0 as 1.1", "1 as 1.2"]));
  expect(missed).toBe(1);
});

/** The same card with the lamp mirrored on it, as a white bar. A much wider one that goes is a new card to the page, and the core asks. */
async function showWithLamp(card: number, pictures = 6): Promise<void> {
  const plain = CARDS[card]!;
  CARDS[card] = plain.map((value, at) => (Math.abs(Math.floor(at / WIDTH) - 80) < 4 ? 255 : value));
  await show(card, pictures);
  CARDS[card] = plain;
}

test("the hint about the lamp stays while it mirrors, and then the card gets another picture", async () => {
  await showWithLamp(0);
  capturer.heard({ capture_id: "c1", state: "done", lamp: true, item_id: "i" }, now);
  await showWithLamp(0, 30);
  expect(states.at(-1)!.lamp).toBe("i");
  expect(sent).toHaveLength(1);
  await show(0, 40);
  expect(states.at(-1)!.lamp).toBeUndefined();
  expect(sent.map(({ placement }) => placement)).toEqual(["1.1", "1.1"]);
});

test("a lamp that is not seen on the card is no hint, and never leads to picture after picture", async () => {
  await show(0);
  capturer.heard({ capture_id: "c1", state: "done", lamp: true, item_id: "i" }, now);
  await show(0, 30);
  expect(states.some(({ lamp }) => lamp)).toBe(false);
  expect(sent).toHaveLength(1);
});

test("a lamp that comes and goes does not lead to picture after picture of one card", async () => {
  await showWithLamp(0);
  for (let round = 0; round < 6; round++) {
    capturer.heard({ capture_id: `c${sent.length}`, state: "done", lamp: true, item_id: "i" }, now);
    await showWithLamp(0, 3);
    if (round === 0) {
      await show(0, 2); // a hand in front of the lamp for a moment
      await showWithLamp(0, 3);
      expect(states.at(-1)!.lamp).toBe("i");
    }
    await show(0, 30);
    expect(states.at(-1)!.lamp).toBeUndefined();
    await showWithLamp(0, 8);
  }
  expect(sent.map(({ placement }) => placement)).toEqual(["1.1", "1.1", "1.1", "1.1"]);
});

test("the hint goes with a later picture that shows the edition, not with a blurred one", async () => {
  await showWithLamp(0);
  capturer.heard({ capture_id: "c1", state: "done", more: true, lamp: true, item_id: "i" }, now);
  await showWithLamp(0, 40);
  capturer.heard({ capture_id: "c2", state: "done", accepted: false, reason: "blurry", more: true }, now);
  expect(states.at(-1)!.lamp).toBe("i");
  await showWithLamp(0, 40);
  capturer.heard({ capture_id: "c3", state: "done" }, now);
  expect(states.at(-1)!.lamp).toBeUndefined();
});

test("the hint goes when no card lies there, however white the table is, but not with a picture nobody could read", async () => {
  await showWithLamp(0);
  capturer.heard({ capture_id: "c1", state: "done", more: true, lamp: true, item_id: "i" }, now);
  await showWithLamp(0, 40);
  capturer.heard({ capture_id: "c2", state: "unread" }, now);
  expect(states.at(-1)!.lamp).toBe("i");
  await showWithLamp(0, 40);
  capturer.press();
  await showWithLamp(0, 2);
  capturer.heard({ capture_id: "c3", state: "done", accepted: false, reason: "no_card" }, now);
  expect(sent).toHaveLength(3);
  expect(states.at(-1)!.lamp).toBeUndefined();
});

/** With fine print on them; a hand and an empty table have none. */
const PRINTED = CARDS.map((card) => card.map((gray, at) => gray + (((at % WIDTH) >> 1) + (Math.floor(at / WIDTH) >> 1)) % 2 * 40));

test("a card in the picture is said, so that it gets its line before it is read; a hand is none", async () => {
  await show(0, 6, 0.066, PRINTED);
  await show(1);
  expect(sent.map(({ card, watched }) => [card, watched])).toEqual([[true, true], [undefined, true]]);
  expect(states.map(({ taken }) => taken)).toContain(true);
  expect(states.at(-1)!.taken).toBe(false);
});

test("the card that lies there at the start, after a pause and when the page comes back is taken like any other", async () => {
  await show(0, 6, 0.066, PRINTED); // it lay there before the camera went on
  expect(sent).toHaveLength(1);
  now += 60; // a pause: nothing is looked at, and another card is laid down
  capturer.resume();
  await show(1, 6, 0.066, PRINTED);
  expect(sent[1]).toMatchObject({ card: true, placement: "1.2", watched: true });
  expect(sent[1]!.began).toBeUndefined(); // nobody saw it
  done("c1");
  done("c2", true);
  now += 60; // a pause in which nothing is changed: it is the same line, but nobody can be sure
  await show(1, 40, 0.066, PRINTED);
  expect(sent).toHaveLength(3);
  expect(sent[2]).toMatchObject({ placement: "1.2" });
  expect(sent[2]).not.toHaveProperty("watched");
});

test("two capturers never use the same name for a placement, and news of a card before stops no first card", async () => {
  // The scan page was opened again, or a second page is open: both count from one.
  for (const page of ["a", "b"]) {
    const again = new Capturer({ outbox, mayPass, onMissed: () => undefined, ask: () => Promise.reject(new Error("lost")), place: () => place(), newId: () => `${page}1`, device: "d", onChange: () => undefined });
    again.open();
    const first = capturer;
    capturer = again;
    await show(0, 6, 0.066, PRINTED);
    capturer = first;
  }
  expect(sent.map(({ placement }) => placement)).toEqual(["1.1", "1.1"]);
  expect(new Set(named).size).toBe(2);
});

test("the line of the card that lies there is known from the answer to its picture", async () => {
  answers = [{ accepted: true, queue: 1, item_id: "i1" }];
  await show(0, 6, 0.066, PRINTED);
  expect(states.at(-1)!.item).toBe("i1");
  await show(1, 6, 0.066, PRINTED);
  expect(states.at(-1)!.item).toBeUndefined();
});

/** The look showed this card still, and the picture of the same moment the next one already, sharper than those before. */
const swap = (card: number, next: number, looks = 1) => show(card, looks, 0.066, CARDS, next);
const shown = async () => Promise.all(frames.map((picture) => picture.text()));

test("a picture taken just as the card is swapped never lands on the line of the card before", async () => {
  start();
  await show(0, 17); // a second picture is due by now
  const before = sent.length;
  await swap(0, 1);
  await show(1, 12);
  await show(1, 12);
  const seen = await shown();
  expect(before).toBeGreaterThan(0);
  expect(sent.length).toBeGreaterThan(before);
  expect(sent.map(({ placement }, at) => [placement, seen[at]])).toEqual(sent.map(({ placement }) => [placement, placement === "1.1" ? "0" : "1"]));
});

test("a card that lay there only for one look gets its line all the same", async () => {
  await show(0, 3); // still at rest for the first time
  await show(1, 12);
  expect(sent[0]).toMatchObject({ placement: "1.1" });
  expect((await shown())[0]).toBe("0");
  expect(sent.some(({ placement }) => placement === "1.2")).toBe(true);
  expect(missed).toBe(0);
});

test("the button pressed as the card is swapped takes the new card", async () => {
  capturer.setUp(false, 0);
  await show(0, 20);
  capturer.press();
  await swap(0, 1);
  await show(1, 12);
  expect(await shown()).toEqual(["1"]);
  expect(sent[0]).not.toMatchObject({ placement: "1.1" });
});
