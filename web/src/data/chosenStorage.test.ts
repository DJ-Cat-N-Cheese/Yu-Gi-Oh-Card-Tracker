import { QueryClient, QueryObserver } from "@tanstack/react-query";
import { afterEach, expect, test, vi } from "vitest";

import { isChoiceLost, storageAfter } from "./chosenStorage";
import { preferencesQuery } from "./preferences";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

test("a renamed storage is not a deleted one", () => {
  expect(storageAfter("Blue", ["Red", "Blue"], ["Red", "Green"])).toBe("Green");
  expect(storageAfter("Blue", ["Red", "Blue"], ["Red"])).toBeNull();
  expect(storageAfter("Blue", ["Red", "Blue"], ["Green", "Blue"])).toBe("Blue");
  expect(storageAfter("Blue", ["Blue", "Red"], ["Red", "Green"])).toBeNull(); // deleted, and a new one was made
});

test.each([["Other", false], ["Old", true]])("a storage is deleted and the server then has %s for new copies: they have none is %s", async (now, isLost) => {
  let stored = "Old";
  vi.stubGlobal("location", { origin: "http://local.test" });
  vi.stubGlobal("fetch", async () => Response.json({ new_copies: { storage: stored } }));
  const client = new QueryClient();
  const leave = new QueryObserver(client, preferencesQuery).subscribe(() => undefined);
  await vi.waitFor(() => expect(client.getQueryData(preferencesQuery.queryKey)?.new_copies?.storage).toBe("Old"));
  vi.useFakeTimers();
  const answer = isChoiceLost(client, "Old");
  await vi.advanceTimersByTimeAsync(100);
  stored = now; // it follows a little later than the news of the collection
  await vi.advanceTimersByTimeAsync(2000);
  expect(await answer).toBe(isLost);
  leave();
});
