import { afterEach, expect, test, vi } from "vitest";

/** A request of the browser's storage that answers on the next turn, or never. */
function request<Result>(result: Result | undefined) {
  return {
    result,
    addEventListener: (type: string, heard: () => void) => {
      if (type === "success" && result !== undefined) setTimeout(heard);
    },
  };
}

/** A storage whose first `silent` openings never answer, as WebKit's can right after the app is opened anew. */
function storage(silent: number) {
  const opened = vi.fn();
  const database = {
    close: () => undefined,
    transaction: () => ({ objectStore: () => ({ count: () => request(1), getAll: () => request([{ id: "a", bytes: new ArrayBuffer(1), meta: {}, taken: 7 }]) }) }),
  };
  vi.stubGlobal("indexedDB", { open: () => (opened(), request(opened.mock.calls.length > silent ? database : undefined)) });
  return opened;
}

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.resetModules();
});

test("a storage that does not answer the first time is asked again, on a new connection", async () => {
  vi.useFakeTimers();
  const opened = storage(2);
  const { keptPictures } = await import("./keptPictures");
  const some = keptPictures!.any();
  const all = keptPictures!.all();
  await vi.advanceTimersByTimeAsync(60_000);
  await expect(some).resolves.toBe(true);
  await expect(all).resolves.toMatchObject([{ id: "a", taken: 7 }]);
  expect(opened.mock.calls.length).toBeLessThan(10);
});

test("one that answers at once is asked once, and one that never does only a few times", async () => {
  vi.useFakeTimers();
  const opened = storage(0);
  const { keptPictures } = await import("./keptPictures");
  const some = keptPictures!.any();
  await vi.advanceTimersByTimeAsync(600_000);
  await expect(some).resolves.toBe(true);
  expect(opened).toHaveBeenCalledTimes(1);

  const never = storage(Infinity);
  void keptPictures!.any().catch(() => undefined);
  await vi.advanceTimersByTimeAsync(600_000);
  expect(never).toHaveBeenCalledTimes(5);
});
