import { QueryClient } from "@tanstack/react-query";
import { expect, test } from "vitest";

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
