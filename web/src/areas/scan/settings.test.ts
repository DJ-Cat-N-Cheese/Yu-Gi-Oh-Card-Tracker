import { notifyManager, QueryClient, QueryObserver } from "@tanstack/react-query";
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
let revision = 1;
let answers: { yes: () => void; no: () => void; save: (as?: Settings) => void }[] = [];
let holdReading: Promise<void> | undefined;
let client = new QueryClient();
let leave = () => undefined as void;

const session = () => ({ revision, settings, target: { collection: settings.collection, gone: null }, undo: [], undo_id: null });
const shown = () => client.getQueryData(sessionQuery.queryKey)!;
const answered = async (which: "yes" | "no") => {
  await vi.waitFor(() => expect(answers).toHaveLength(1));
  answers.shift()![which]();
};
/** Long enough for an answer to reach the page. */
const settled = () => new Promise((resolve) => setTimeout(resolve, 20));

beforeEach(async () => {
  settings = START;
  revision = 1;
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
    let saved: ReturnType<typeof session> | undefined;
    const save = (as = changed(settings, change)) => {
      if (saved) return;
      settings = as;
      revision++;
      saved = session();
    };
    return new Promise<Response>((resolve) => answers.push({
      save,
      yes: () => {
        save();
        resolve(Response.json(saved));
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
  expect(await place).toEqual({ condition: "Near Mint", storage: null, slot: null });
});

test("a slow answer does not take back what another device chose since", async () => {
  saveSettings(client, { defaults: { condition: "Played" } });
  await vi.waitFor(() => expect(answers).toHaveLength(1));
  answers[0]!.save(); // its answer is on the way
  settings = changed(settings, { defaults: { storage: "Red" }, auto_slot: { enabled: true, slot: 7 } });
  revision++;
  await client.invalidateQueries({ queryKey: sessionQuery.queryKey });
  await answered("yes");
  await settled();
  expect(shown().settings).toMatchObject({ defaults: { condition: "Played", storage: "Red" }, auto_slot: { enabled: true, slot: 7 } });
});

test("a session that starts anew with a smaller revision is shown", async () => {
  revision = 50;
  await client.invalidateQueries({ queryKey: sessionQuery.queryKey });
  revision = 2; // from a backup
  settings = changed(START, { defaults: { storage: "Blue" } });
  await client.invalidateQueries({ queryKey: sessionQuery.queryKey });
  expect(shown().settings.defaults.storage).toBe("Blue");
  saveSettings(client, { defaults: { condition: "Played" } });
  await answered("yes");
  await settled();
  expect(shown()).toMatchObject({ revision: 3, settings: { defaults: { storage: "Blue", condition: "Played" } } });
});

test("a picture says which slot the page showed when it was taken, not one chosen since", async () => {
  saveSettings(client, { auto_slot: { enabled: true, slot: 2 } });
  const place = placeOfNewCard(client);
  saveSettings(client, { auto_slot: { slot: 6 } });
  await answered("yes");
  await answered("yes");
  expect(await place).toEqual({ condition: "Near Mint", storage: null, slot: { page: 1, slot: 2 } });
});

test("a typed slot that a card has is said, together with the free one the page shows then", async () => {
  settings = changed(START, { auto_slot: { enabled: true } });
  await client.invalidateQueries({ queryKey: sessionQuery.queryKey });
  saveSettings(client, { auto_slot: { page: 1, slot: 2 } });
  await vi.waitFor(() => expect(answers).toHaveLength(1));
  answers[0]!.save(changed(settings, { auto_slot: { page: 1, slot: 5 } })); // the server goes on to the free one
  await answered("yes");
  await settled();
  expect(shown().settings.auto_slot).toMatchObject({ page: 1, slot: 5 });
  saveSettings(client, { auto_slot: { page: 2, slot: 1 } });
  await answered("yes");
  await settled();
  expect(messageStore.get().map(({ text }) => text)).toEqual(["Page 1, slot 2 is taken. Next free: page 1, slot 5"]);
});

test("the page has been told what was typed before the answer to it takes its place, also when the page is slow to tell", async () => {
  settings = changed(START, { auto_slot: { enabled: true, slot: 3 } });
  await client.invalidateQueries({ queryKey: sessionQuery.queryKey });
  await settled();
  notifyManager.setScheduler((run) => setTimeout(run, 50)); // a busy page: the answer is here before it has told anybody
  const told: number[] = [];
  // As a component hears of it: when its turn comes, and then it sees what there is by then.
  const stop = new QueryObserver(client, sessionQuery).subscribe(notifyManager.batchCalls(() => told.push(shown().settings.auto_slot.slot)));
  saveSettings(client, { auto_slot: { slot: 2 } }); // a card has that one
  while (answers.length === 0) await new Promise((done) => setTimeout(done, 1));
  answers[0]!.save(changed(settings, { auto_slot: { slot: 3 } }));
  answers.shift()!.yes();
  await new Promise((done) => setTimeout(done, 200));
  stop();
  notifyManager.setScheduler((run) => setTimeout(run, 0));
  expect(told[0]).toBe(2);
  expect(told.at(-1)).toBe(3);
});
