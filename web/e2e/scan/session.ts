import { expect as plain, type Page } from "@playwright/test";

import { test as base } from "../quiet";
import { change, makeCollection, ownPreferences, signIn } from "../app/helpers";
import { fakeCamera } from "./fakeCamera";

/** The tests share one server with others: a card may take a while to be read. */
export const expect = plain.configure({ timeout: 15_000 });

const LOCK = "Scan tests";

/**
 * There is one scan session in an installation, and all tests share one server. So one test at a time has it: whoever
 * can create the collection called LOCK. The waiting does not count as time of the test.
 */
export const test = base.extend<{ alone: void }>({
  alone: [
    async ({ page }, use) => {
      await signIn(page);
      const path = `/api/v1/collections/${encodeURIComponent(LOCK)}.json`;
      const headers = { "X-OpenYuGi-Client": "web" };
      await expect(async () => {
        expect((await page.request.post("/api/v1/collections", { data: { name: LOCK }, headers })).ok()).toBe(true);
      }).toPass({ timeout: 600_000, intervals: [500] });
      await use();
      await page.goto("about:blank").catch(() => undefined); // an open scan page would take the camera from the next test
      await page.request.delete(path, { headers });
    },
    { auto: true, timeout: 620_000 },
  ],
});

const START = {
  defaults: { language: "EN", condition: "Near Mint", storage: null }, same_for_all: { language: null, first_edition: null, mixed_editions: false },
  auto_slot: { enabled: false, page: 1, slot: 1, slots_per_page: 9 }, paused: false, hands_free: true, sound: true, vibration: true, rotation: 0,
  keep_card_pictures: true, keep_camera_pictures: false, reading_paused: false, reader: "automatic", result_ms: 2500,
};

interface Listed {
  items: { id: string; revision: number }[];
}
export async function items(page: Page): Promise<(Listed["items"][number] & Record<string, unknown>)[]> {
  return ((await (await page.request.get("/api/v1/scan/items")).json()) as { items: (Listed["items"][number] & Record<string, unknown>)[] }).items;
}

/**
 * An empty session that saves to a collection of this test. Returns its file name. `choices`: what the pages remember;
 * the scanned cards are a list, because most tests read its rows.
 */
export async function emptySession(page: Page, name: string, storages: string[] = [], choices: Record<string, unknown> = {}): Promise<string> {
  const file = await makeCollection(page, name, [], storages);
  const session = (await (await page.request.get("/api/v1/scan/session")).json()) as { pictures: { capture_id: string }[] };
  for (const { capture_id: id } of session.pictures) await change(page, "POST", `/scan/captures/${id}`, { action: "discard" });
  const left = await items(page);
  if (left.length > 0) await change(page, "POST", "/scan/items/batch", { action: "remove", items: left.map(({ id, revision }) => ({ id, revision })) });
  await change(page, "DELETE", "/scan/session", undefined);
  // Whoever scanned in the test before holds the camera for a minute.
  await change(page, "POST", "/scan/session/camera", { device_id: "test", name: "Test", take_over: true });
  await change(page, "DELETE", "/scan/session/camera?device_id=test", undefined);
  await change(page, "PATCH", "/scan/session", { ...START, collection: file });
  await ownPreferences(page, { collection: file, choices: { "scan.look": "list", ...choices } });
  await fakeCamera(page);
  return file;
}

let sent = 0;
/**
 * Cards of `demo.py` that are in the session already, sent as another device would, each clearly laid down unless `laid` is false. `shows`: see `stand_in.py`. Sent again
 * with the same `placement`, it is a later picture of that card, which is read once more.
 */
export async function scanned(page: Page, ...cards: { number: number; shows?: Parameters<typeof import("./fakeCamera").pictureFile>[2]; placement?: string; laid?: boolean }[]): Promise<void> {
  const { pictureFile } = await import("./fakeCamera");
  await page.goto("/api/docs-not-there");
  for (const { number, shows, placement, laid = true } of cards) {
    const file = await pictureFile(page, number, shows);
    const id = `test.${Date.now()}.${sent++}`;
    const answer = await page.request.post("/api/v1/scan/captures", {
      headers: { "X-OpenYuGi-Client": "web" },
      multipart: { frame: file, meta: JSON.stringify({ capture_id: id, device_id: "test", placement: placement ?? id, ...(laid && { began: "laid" }), trigger: "file", sequence: sent }) },
    });
    const said = (await answer.json()) as { accepted: boolean; reason?: string | null };
    expect(said, `the server refused the picture: ${said.reason}`).toMatchObject({ accepted: true });
  }
  await expect.poll(async () => ((await (await page.request.get("/api/v1/scan/session")).json()) as { counts: { waiting_pictures: number } }).counts.waiting_pictures).toBe(0);
  await change(page, "DELETE", "/scan/session/camera?device_id=test", undefined);
}

/** Copies of all cards in a collection. */
export async function copiesIn(page: Page, file: string): Promise<number> {
  const answer = (await (await page.request.get(`/api/v1/collections/${encodeURIComponent(file)}/compact`)).json()) as { entries: { quantity: number[] } };
  return answer.entries.quantity.reduce((sum, quantity) => sum + quantity, 0);
}
