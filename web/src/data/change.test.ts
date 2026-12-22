import { QueryClient } from "@tanstack/react-query";
import { expect, test } from "vitest";

import { collectionKey } from "./catalog";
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
