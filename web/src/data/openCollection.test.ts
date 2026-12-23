import { QueryClient } from "@tanstack/react-query";
import { afterEach, expect, test, vi } from "vitest";

import { collectionName, collectionsQuery } from "./openCollection";
import { preferencesQuery } from "./preferences";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

test("a collection is called like its file", () => {
  expect(["My cards.json", "old.yaml", "v1.2.json"].map(collectionName)).toEqual(["My cards", "old", "v1.2"]);
});

test("if the server still names a file that is not in its list, it is asked once more, and not with every list", async () => {
  vi.useFakeTimers();
  vi.stubGlobal("location", { origin: "http://local.test" });
  let [asked, answers] = [0, ["Old.json", "New.json"]];
  vi.stubGlobal("fetch", async (request: Request) => {
    const body = request.url.endsWith("/preferences") ? { collection: answers[Math.min(asked++, answers.length - 1)] } : { collections: ["Aaa.json", "New.json"] };
    return new Response(JSON.stringify(body), { headers: { "Content-Type": "application/json" } });
  });
  const client = new QueryClient();
  const list = async () => {
    const loading = client.fetchQuery({ ...collectionsQuery, staleTime: 0 });
    await vi.runAllTimersAsync();
    await loading;
    return client.getQueryData(preferencesQuery.queryKey)?.collection;
  };
  client.setQueryData(preferencesQuery.queryKey, { collection: "Old.json" });
  expect(await list()).toBe("New.json");
  expect(asked).toBe(2);
  [asked, answers] = [0, ["Lost.json"]]; // its file was taken away by hand
  client.setQueryData(preferencesQuery.queryKey, { collection: "Lost.json" });
  expect(await list()).toBe("Lost.json");
  expect(asked).toBe(2);
  await list();
  expect(asked).toBe(3);
});
