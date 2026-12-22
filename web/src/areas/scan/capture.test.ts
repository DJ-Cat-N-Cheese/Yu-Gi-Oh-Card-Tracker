import { beforeEach, expect, test, vi } from "vitest";

import { Capturer, type CaptureMeta, type CaptureState, type View } from "./capture";
import { HEIGHT, WIDTH } from "./follow";

const CARDS = [1, 2, 3].map((card) => Float64Array.from({ length: WIDTH * HEIGHT }, (_, at) => {
  const x = at % WIDTH;
  const y = Math.floor(at / WIDTH);
  return 120 + 60 * Math.sin(x * (0.1 + 0.07 * card)) * Math.cos(y * (0.05 + 0.04 * card));
}));

let sent: CaptureMeta[];
let answers: (Error | { accepted: boolean; reason?: "queue_full" | "paused"; queue: number })[];
let states: CaptureState[];
let freed: number;
let now: number;
let capturer: Capturer;
let place: () => Promise<CaptureMeta["place"]>;

beforeEach(() => {
  [sent, answers, states, freed, now] = [[], [], [], 0, 0];
  let id = 0;
  place = () => Promise.resolve({ condition: "Near Mint", storage: "Box" });
  capturer = new Capturer({
    send: (_, meta) => {
      sent.push(meta);
      const answer = answers.shift() ?? { accepted: true, queue: 1 };
      return answer instanceof Error ? Promise.reject(answer) : Promise.resolve(answer);
    },
    ask: vi.fn((capture_id: string) => Promise.resolve({ capture_id, state: "done" as const })),
    mayPass: (error) => (error as Error).message === "lost",
    place: () => place(),
    newId: () => `c${++id}`,
    device: "d",
    onChange: (state) => states.push(state),
  });
});

/** The camera shows this card for so many pictures. */
async function show(card: number, pictures = 6): Promise<void> {
  const view: View = {
    gray: CARDS[card]!, sharp: () => 1,
    shot: () => ({ jpeg: () => Promise.resolve(new Blob(["x"])), free: () => freed++ }),
  };
  for (let i = 0; i < pictures; i++) {
    now += 0.066;
    capturer.look(view, now);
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

test("a picture that did not arrive is sent again as the same one", async () => {
  answers = [new Error("lost"), new Error("lost"), { accepted: true, queue: 1 }];
  await show(0);
  expect(states.at(-1)!.stuck).toBe("connection");
  await show(0, 60);
  expect(sent.map(({ capture_id: id }) => id)).toEqual(["c1", "c1", "c1"]);
  expect(states.at(-1)!.stuck).toBeUndefined();
});

test("a full queue is waited for, a pause is not", async () => {
  answers = [{ accepted: false, reason: "queue_full", queue: 8 }];
  await show(0);
  expect(states.at(-1)!.stuck).toBe("queue_full");
  await show(0, 20);
  expect(sent.map(({ capture_id: id }) => id)).toEqual(["c1", "c1"]);
  answers = [{ accepted: false, reason: "paused", queue: 0 }];
  await show(1, 30);
  expect(sent).toHaveLength(3);
  expect(states.at(-1)).toMatchObject({ stuck: "paused", reading: false });
  capturer.resume();
  await show(1);
  expect(sent[3]!.placement).toBe("2.1"); // the card that was refused is not forgotten
});

test("without hands-free only the button takes pictures", async () => {
  capturer.setUp(false, 0);
  await show(0, 20);
  expect(sent).toHaveLength(0);
  capturer.press();
  await show(0, 1);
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
