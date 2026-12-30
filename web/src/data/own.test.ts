import { afterAll, beforeAll, expect, test, vi } from "vitest";

import { queryClient } from "./queryClient";

/** What the module listens for on the window, to act as a person does: an event of a script is not counted. */
const listening: Record<string, (event: Event) => void> = {};
let isOwnDoing: typeof import("./own").isOwnDoing;
beforeAll(async () => {
  vi.stubGlobal("window", { addEventListener: (name: string, hear: (event: Event) => void) => (listening[name] = hear) });
  vi.stubGlobal("requestAnimationFrame", () => 0);
  vi.stubGlobal("cancelAnimationFrame", () => undefined);
  ({ isOwnDoing } = await import("./own"));
});
afterAll(() => {
  vi.unstubAllGlobals();
  queryClient.clear();
});

const click = () => listening.click!({ isTrusted: true } as Event);
const load = (key: string, data: object) => queryClient.fetchQuery({ queryKey: ["collections", key], queryFn: () => data, staleTime: 0 });

test("what is asked for the first time, or comes again as it was, does not make a change of the person's another's", async () => {
  await load("list", { rows: [1] });
  click();
  await load("warning", { problem: null }); // e.g. a part of the page that is loaded when it is idle
  await load("list", { rows: [1] });
  expect(isOwnDoing()).toBe(true);
});

test("other rows that arrive after a press are another's change", async () => {
  await load("other", { rows: [1] });
  click();
  await load("other", { rows: [1, 2] });
  expect(isOwnDoing()).toBe(false);
});
