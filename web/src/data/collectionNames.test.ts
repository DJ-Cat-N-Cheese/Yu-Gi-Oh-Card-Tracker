import { QueryClient, QueryObserver } from "@tanstack/react-query";
import { expect, test, vi } from "vitest";

import { closeMessage, messageStore } from "../ui/say";
import { page } from "./whichOpen";

import { collectionRenamed, freeName, nameProblem } from "./collectionNames";
import { collectionsQuery } from "./openCollection";
import { preferencesQuery } from "./preferences";

const FILES = ["Main.json", "Älter.yaml", "カード.json"];

test("a taken name is refused, also with other capitals and under another ending", () => {
  expect(nameProblem("Main", FILES)).toBe("There is a collection with this name");
  expect(nameProblem(" MAIN ", FILES)).toContain("There is already Main");
  expect(nameProblem("a\u0308lter", FILES)).toContain("There is already Älter");
  expect(nameProblem("MAIN", FILES, "Main.json")).toBeUndefined();
  expect(nameProblem("älter", FILES, "Main.json")).toContain("There is already Älter");
});

test("names that only look alike are free", () => {
  for (const name of ["Main 2", "Main+", "Alter", "魔法", "v1.5"]) expect(nameProblem(name, FILES)).toBeUndefined();
});

test("what cannot be a file name says why", () => {
  expect(nameProblem("  ", FILES)).toBe("Enter a name");
  for (const name of ["a/b", "a\\b", "..", ".hidden", "New.json", "ä".repeat(101)]) expect(nameProblem(name, FILES)).toMatch(/^Use a/);
});

test("one name on a Mac or on Windows is one name here", () => {
  for (const [taken, wanted] of [["Straße", "STRASSE"], ["strasse", "Straße"], ["Caf\u00E9", "CAFE\u0301"]]) {
    expect(nameProblem(wanted!, [`${taken}.json`])).toBe(`There is already ${taken}, which is the same name`);
  }
});

test("what Windows refuses is refused everywhere", () => {
  for (const name of ["a:b", "a?b", "a*b", "<a>", 'a"b', "a|b", "a\tb", "a\nb", "trail.", "%2e%2e", "a／b"]) expect(nameProblem(name, [])).toMatch(/^Use a name without/);
  for (const name of ["CON", "nul", "com1.x", "LPT¹"]) expect(nameProblem(name, [])).toContain("Windows keeps this name");
  for (const name of ["Console", "com", "100 % holo", "Nullify"]) expect(nameProblem(name, [])).toBeUndefined();
});

test("a free name like a taken one", () => {
  expect(freeName("Straße", ["Straße.json", "STRASSE 2.json"])).toBe("Straße 3");
});

test("after two quick renames elsewhere the message names the collection as it is called now", () => {
  const client = new QueryClient();
  vi.stubGlobal("document", { querySelectorAll: () => [] }); // no window is open
  client.setQueryData(collectionsQuery.queryKey, ["Other.json", "Second.json"]);
  client.setQueryData(preferencesQuery.queryKey, { collection: "Second.json" } as never); // the choice followed the rename already
  page.shown = "Other.json";
  page.left = { gone: "First.json", next: "Other.json" };
  collectionRenamed(client, "First.json", "Second.json");
  collectionRenamed(client, "Second.json", "Third.json");
  expect(messageStore.get().map(({ text }) => text)).toEqual(["'First' was not deleted, it has a new name. You are in 'Third' again."]);
});

test("renamed again after another one was opened, nothing says that one is in it", () => {
  const client = new QueryClient();
  vi.stubGlobal("document", { querySelectorAll: () => [] });
  messageStore.get().forEach(({ id }) => closeMessage(id));
  client.setQueryData(collectionsQuery.queryKey, ["Else.json", "Newer.json"]);
  client.setQueryData(preferencesQuery.queryKey, { collection: "Newer.json" } as never);
  page.shown = "Else.json";
  page.left = { gone: "Old.json", next: "Else.json" };
  collectionRenamed(client, "Old.json", "Newer.json");
  page.shown = "Else.json"; // somebody switched while the message stands
  collectionRenamed(client, "Newer.json", "Newest.json");
  expect(messageStore.get().map(({ text }) => text)).toEqual(["'Old' was not deleted, it has a new name. You are in 'Newer' again."]);
});

test("a list that was asked before a rename does not bring the old name back", async () => {
  const client = new QueryClient();
  const { queryKey } = collectionsQuery;
  client.setQueryData(queryKey, ["Demo.json", "Old.json"]);
  const answers: ((files: string[]) => void)[] = [];
  const shown = new QueryObserver(client, { queryKey, queryFn: () => new Promise<string[]>((answer) => void answers.push(answer)) });
  const stop = shown.subscribe(() => undefined); // on the page, and asked at once
  collectionRenamed(client, "Old.json", "New.json");
  answers[0]!(["Demo.json", "Old.json"]);
  await new Promise((done) => setTimeout(done));
  expect(client.getQueryData(queryKey)).toEqual(["Demo.json", "New.json"]);
  answers[1]!(["Demo.json", "New.json", "Old.json"]); // it is asked again, and another one has the old name by now
  await new Promise((done) => setTimeout(done));
  expect(client.getQueryData(queryKey)).toEqual(["Demo.json", "New.json", "Old.json"]);
  stop();
});

test("a list that is loaded for the first time during a rename is asked for again, once", async () => {
  const client = new QueryClient();
  const { queryKey } = collectionsQuery;
  const answers: ((files: string[]) => void)[] = [];
  // Like the real one it can be given up: it reads `signal`.
  const shown = new QueryObserver(client, { queryKey, queryFn: ({ signal }) => new Promise<string[]>((answer) => void (signal && answers.push(answer))) });
  const stop = shown.subscribe(() => undefined);
  collectionRenamed(client, "Old.json", "New.json");
  await new Promise((done) => setTimeout(done));
  answers[0]!(["Demo.json", "Old.json"]);
  answers[1]?.(["Demo.json", "New.json"]);
  await new Promise((done) => setTimeout(done));
  expect(client.getQueryData(queryKey)).toEqual(["Demo.json", "New.json"]);
  expect(answers).toHaveLength(2);
  expect(client.isFetching({ queryKey })).toBe(0);
  stop();
});
