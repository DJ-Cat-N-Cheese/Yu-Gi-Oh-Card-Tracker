import { QueryClient } from "@tanstack/react-query";
import { describe, expect, test, vi } from "vitest";

import type { Batch, useBatches } from "./batches";
import { collectionKey } from "./keys";
import { useMove } from "./move";
import { testLibrary } from "./testLibrary";

// No DOM here: the hook is called once, as one page that stays.
const sent = vi.hoisted(() => ({ client: undefined as unknown, batches: [] as unknown[], shown: undefined as unknown }));
vi.mock("react", async (real) => ({ ...(await real<typeof import("react")>()), useRef: (value: unknown) => ({ current: value }) }));
vi.mock("@tanstack/react-query", async (real) => ({ ...(await real<typeof import("@tanstack/react-query")>()), useQueryClient: () => sent.client }));
vi.mock("./preferences", async (real) => ({ ...(await real<typeof import("./preferences")>()), usePreferences: () => ({}), useRememberChoice: () => () => undefined }));
vi.mock("./batches", async (real) => ({
  ...(await real<typeof import("./batches")>()),
  useBatches: (shown: unknown) => {
    sent.shown = shown;
    return { add: (batch: unknown) => sent.batches.push(batch) };
  },
}));

const copy = { id: 1, code: "AAA-EN001", rarity: "Common" };
const library = testLibrary([{ id: 1, name: "Azure Wizard", printings: [{ code: "AAA-EN001", rarity: "Common" }] }], [
  { ...copy, quantity: 2, storage: "Red" },
  { ...copy, quantity: 1, language: "DE" },
]);
const { file } = library.collection!;

describe("a move in parts whose answer was lost", () => {
  test("is still known when it is tried again, and the next move can follow", () => {
    const client = new QueryClient();
    client.setQueryData(collectionKey(file), library.collection);
    sent.client = client;
    const move = useMove();
    const shown = sent.shown as NonNullable<Parameters<typeof useBatches>[0]>;
    move.move(library, [0], { to: "Blue" });
    const batch = sent.batches[0] as Batch;
    shown.settled([], { ...batch }, false); // no answer: the queue lets it go
    shown.settled([{ batch, done: 0 }], { ...batch }, true); // "Try again" saved a part, the next one waits
    const places = () => {
      const now = client.getQueryData<typeof library.collection>(collectionKey(file))!;
      return now!.entries.quantity.map((quantity, stack) => `${quantity} ${now!.storages[now!.entries.storage[stack] ?? -1]?.name ?? "-"}`);
    };
    expect(places()).not.toContain("2 Red"); // shown at its new place again
    expect(() => move.move(library, [1], { to: "Blue" })).not.toThrow();
    expect(places()).not.toContain("2 Red");
  });
});
