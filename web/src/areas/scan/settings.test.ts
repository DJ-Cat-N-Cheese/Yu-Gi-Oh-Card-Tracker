import { QueryClient, QueryObserver } from "@tanstack/react-query";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { sessionQuery } from "../../data/scan";
import { changed, type Settings, type SettingsChange } from "../../data/scanSettings";
import { closeMessage, messageStore } from "../../ui/say";
import { placeOfNewCard, saveSettings } from "./data";

const START = {
  collection: "A.json", defaults: { language: "EN", condition: "Near Mint", storage: null }, same_for_all: { language: null, first_edition: null, mixed_editions: false },
  auto_slot: { enabled: false, page: 1, slot: 1, slots_per_page: 9 },
} as unknown as Settings;

/** What the server has, and its answers to changes that were not given yet, the oldest first. */
let settings = START;
let answers: { yes: () => void; no: () => void }[] = [];
let holdReading: Promise<void> | undefined;
let client = new QueryClient();
let leave = () => undefined as void;

const session = () => ({ settings, target: { collection: settings.collection, gone: null }, undo: [], undo_id: null });
const shown = () => client.getQueryData(sessionQuery.queryKey)!;
const answered = async (which: "yes" | "no") => {
  await vi.waitFor(() => expect(answers).toHaveLength(1));
  answers.shift()![which]();
};
/** Long enough for an answer to reach the page. */
const settled = () => new Promise((resolve) => setTimeout(resolve, 20));

beforeEach(async () => {
  settings = START;
  answers = [];
  holdReading = undefined;
  vi.stubGlobal("location", { origin: "http://local.test" });
  vi.stubGlobal("fetch", async (request: Request) => {
    if (request.method === "GET") {
      const now = session();
      await holdReading;
      return Response.json(now);
    }
    const change = (await request.json()) as SettingsChange;
    return new Promise<Response>((resolve) => answers.push({
      yes: () => {
        settings = changed(settings, change);
        resolve(Response.json(session()));
      },
      no: () => resolve(Response.json({ error: { code: "invalid", message: "Not possible" } }, { status: 422 })),
    }));
  });
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  leave = new QueryObserver(client, sessionQuery).subscribe(() => undefined);
  await vi.waitFor(() => expect(shown()).toBeDefined());
});
afterEach(() => {
  leave();
  for (const { id } of messageStore.get()) closeMessage(id);
  vi.unstubAllGlobals();
});

test("the answer to an earlier choice does not take a later one off the page", async () => {
  saveSettings(client, { defaults: { language: "DE" } });
  saveSettings(client, { collection: "B.json", defaults: { storage: null } });
  saveSettings(client, { defaults: { storage: "Blue", condition: "Played" } });
  saveSettings(client, { same_for_all: { first_edition: true } });
  saveSettings(client, { auto_slot: { enabled: true } });
  saveSettings(client, { auto_slot: { slot: 9 } });
  for (let left = 6; left > 0; left--) {
    expect(shown()).toMatchObject({
      settings: { collection: "B.json", defaults: { language: "DE", storage: "Blue", condition: "Played" }, same_for_all: { first_edition: true }, auto_slot: { enabled: true, slot: 9 } },
      target: { collection: "B.json" },
    });
    await answered("yes");
    await settled();
  }
  expect(shown().settings).toEqual(settings);
  expect(settings.auto_slot).toMatchObject({ enabled: true, slot: 9 });
});

test("what is loaded anew meanwhile does not either, also if it comes after the answer", async () => {
  saveSettings(client, { auto_slot: { enabled: true } });
  await client.invalidateQueries({ queryKey: sessionQuery.queryKey });
  expect(shown().settings.auto_slot.enabled).toBe(true);
  let arrive!: () => void;
  holdReading = new Promise((resolve) => { arrive = resolve; });
  void client.invalidateQueries({ queryKey: sessionQuery.queryKey }); // read before the change is saved
  await settled();
  holdReading = undefined;
  await answered("yes");
  await settled();
  arrive();
  await settled();
  expect(shown().settings.auto_slot.enabled).toBe(true);
});

test("a refused choice goes back and says so; those made after it stay", async () => {
  saveSettings(client, { defaults: { condition: "Played" } });
  saveSettings(client, { collection: "Gone.json", defaults: { storage: "Red" } });
  saveSettings(client, { defaults: { language: "DE" } });
  await answered("yes");
  await answered("no");
  await vi.waitFor(() => expect(messageStore.get().map(({ text }) => text)).toEqual([expect.stringMatching(/^Not saved\. /)]));
  await settled();
  expect(shown()).toMatchObject({ settings: { collection: "A.json", defaults: { condition: "Played", storage: null, language: "DE" } }, target: { collection: "A.json" } });
  await answered("yes");
  await settled();
  expect(shown().settings).toEqual(settings);
});

test("a picture after a refused choice waits for those made after it too", async () => {
  saveSettings(client, { defaults: { storage: "Red" } });
  const place = placeOfNewCard(client);
  saveSettings(client, { defaults: { condition: "Played" } });
  await answered("no");
  await answered("no");
  expect(await place).toEqual({ condition: "Near Mint", storage: null });
});
