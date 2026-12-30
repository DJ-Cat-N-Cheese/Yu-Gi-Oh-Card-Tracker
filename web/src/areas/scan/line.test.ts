import { expect, test } from "vitest";

import type { Item } from "../../data/scan";
import { NOTHING_YET } from "./capture";
import { cameraLine, lampHint } from "./line";

const card = (id: string, ...open: string[]) => ({ id, open }) as unknown as Item;

test("the hint about the lamp ends with an answer about that very card", () => {
  const seen = { ...NOTHING_YET, lamp: "a" };
  const words = "Move the lamp to the side: the edition cannot be read";
  expect(lampHint(NOTHING_YET, [card("a", "edition")])).toBeUndefined();
  expect(lampHint(seen, [card("a", "edition"), card("b")])).toBe(words);
  expect(lampHint(seen, undefined)).toBe(words); // the list may come later than the news
  expect(lampHint(seen, [card("a", "rarity"), card("b", "edition")])).toBeUndefined();
});

const session = { engine: { status: "ready", message: null }, camera: null, counts: { waiting_pictures: 9 }, settings: { paused: false, reading_paused: false } } as never;
const says = (capture: Partial<typeof NOTHING_YET>, latest?: Partial<Item>) =>
  cameraLine({ camera: "on", session, problem: undefined, capture: { ...NOTHING_YET, placement: 1, ...capture }, latest: latest as Item }).text;

test("the next card may come as soon as there is a picture, however many wait; Wait only if one would be lost", () => {
  expect(says({ reading: true })).toBe("Hold still");
  expect(says({ reading: true, taken: true, waiting: 12, stuck: "queue_full" })).toBe("Got it, next card");
  expect(says({ taken: true, waiting: 20, full: true })).toBe("Wait, 20 pictures to send");
});

test("the first unsent picture is called out before a reload can lose it", () => {
  expect(says({ reading: true, taken: true, waiting: 1 })).toBe("Sending, keep this tab open. Next card");
  expect(says({ reading: true, taken: true, waiting: 0 })).toBe("Got it, next card");
});

test("what is still open is named, never only Review", () => {
  const latest = { state: "needs_review", question: "edition", name: "Crimson Dragon", set_code: "LOB-EN001", open: ["edition"] } as const;
  expect(says({ taken: true }, { ...latest, open: [...latest.open] })).toBe("Got it, next card. Open: the edition");
  expect(says({ taken: true }, { ...latest, question: "printing", open: ["printing", "rarity", "edition"] })).toBe("Got it, next card. Open: the set code and the rarity");
  expect(says({ taken: true }, { ...latest, name: null, question: "card", open: ["card"] })).toBe("Got it, but not recognized. Next card");
  expect(says({ taken: true }, { ...latest, question: "possible_copy", open: [] })).toBe("Same card again, or one more?");
});

test("a card that only got the mark \"seen again\" is said on the picture, with one press for one more", () => {
  const line = cameraLine({ camera: "on", session, problem: undefined, capture: { ...NOTHING_YET, placement: 2, taken: true }, latest: { ...card("a"), state: "ready", name: "Test card" }, seenAgain: true });
  expect(line).toEqual({ tone: "warn", text: "Seen again: Test card. Next card", action: { label: "One more", does: "oneMore" } });
});
