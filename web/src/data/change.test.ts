import { QueryClient, QueryObserver } from "@tanstack/react-query";
import { expect, test, vi } from "vitest";

import { ApiError } from "../api/errors";
import { type Once, sendAttempt } from "./change";
import { collectionKey } from "./keys";
import { refresh } from "./refresh";

test("a change to the collections makes the open one load again", async () => {
  const client = new QueryClient();
  client.setQueryData(collectionKey("Demo.json"), {});
  client.setQueryData(["decks", "list"], []);
  await refresh(client, ["collections"]);
  expect(client.getQueryState(collectionKey("Demo.json"))?.isInvalidated).toBe(true);
  expect(client.getQueryState(["decks", "list"])?.isInvalidated).toBe(false);
});

test("news during a load does not stop it; one more load follows, however much news there was", async () => {
  const client = new QueryClient();
  const answers: ((value: number) => void)[] = [];
  const stopped: boolean[] = [];
  const queryKey = collectionKey("Slow.json");
  const observer = new QueryObserver<number>(client, {
    queryKey,
    queryFn: ({ signal }) => new Promise((resolve) => {
      signal.addEventListener("abort", () => stopped.push(true));
      answers.push(resolve);
    }),
  });
  const leave = observer.subscribe(() => undefined);
  const news = [1, 2, 3].map(() => refresh(client, ["collections"]));
  await Promise.resolve();
  expect(answers).toHaveLength(1);
  answers[0]!(1);
  await vi.waitFor(() => expect(answers).toHaveLength(2));
  expect(client.getQueryData(queryKey)).toBe(1); // a slow device sees something at last
  answers[1]!(2);
  await Promise.all(news);
  expect([client.getQueryData(queryKey), answers.length, stopped]).toEqual([2, 2, []]);
  leave();
});

test("a slow load is not stopped while the server is there, a lost one is", async () => {
  vi.useFakeTimers();
  const fetches = vi.spyOn(globalThis, "fetch").mockImplementation(async () => new Response("{}"));
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  let stopped = 0;
  const observer = new QueryObserver(client, {
    queryKey: collectionKey("Slow.json"),
    queryFn: ({ signal }) => new Promise(() => signal.addEventListener("abort", () => stopped++)),
  });
  const leave = observer.subscribe(() => undefined);
  void refresh(client, ["collections"]);
  await vi.advanceTimersByTimeAsync(100_000);
  expect(stopped).toBe(0);
  await vi.advanceTimersByTimeAsync(40_000); // nothing at all for two minutes
  expect(stopped).toBe(1);
  leave();
  fetches.mockRestore();
  vi.useRealTimers();
});

test("a query outside the areas does not compile", () => {
  // @ts-expect-error -- "collection" is no area, so no change would ever refresh it
  expect(new QueryClient().getQueryData(["collection", "Demo.json"])).toBeUndefined();
});

test("a key that was used for something else gets a new one only if a file says it cannot be the same", async () => {
  const keys: string[] = [];
  const send = async (_input: unknown, once: Once) => {
    keys.push(once["Idempotency-Key"]);
    if (keys.length === 1) throw new ApiError(422, { detail: "Used", code: "idempotency_key_reused" });
    return "saved";
  };
  await expect(sendAttempt({ input: { quantity: 2 }, key: "first", send })).rejects.toThrow("Used");
  expect(keys).toEqual(["first"]); // the first request may have been saved: a second one would do it twice
  keys.length = 0;
  expect(await sendAttempt({ input: { file: new File(["other"], "list.csv") }, key: "first", send })).toBe("saved");
  expect(keys[1]).not.toBe("first");
});
