import { expect, type Page } from "@playwright/test";

import { test } from "../quiet";
import { expectAccessible, expectNoSidewaysScroll, signIn } from "./helpers";

declare const Buffer: { from: (text: string, kind?: string) => never }; // no Node types are installed
declare const process: { env: Record<string, string | undefined> };

const DOT = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==";
const PICTURE = { name: "card.png", mimeType: "image/png", buffer: Buffer.from(DOT, "base64") };
const HIT = { card_id: 1200, name: "Ashen Guardian 200", score: 0.91 };
const FOUND = {
  card_found: true, name: HIT.name, card_id: 1200, set_code: "DS18-EN200", sure: false, reason: "set_code_missing", total_ms: 812.4,
  pictures: [{ title: "Card found", image: `data:image/png;base64,${DOT}` }, { title: "Artwork", image: `data:image/png;base64,${DOT}` }],
  text: { set_code: "DS18-EN200", name: null, passcode: null, raw: "a very long text without any space ".repeat(8) },
  readings: [{ kind: "set_code", read: "DS1B-EN200", status: "corrected", value: "DS18-EN200", options: ["DS18-EN200"] }],
  methods: [{ method: "Artwork", top: [HIT], confident: true, ms: 40.2, detail: null }, { method: "Name", top: [], confident: false, ms: 3, detail: "no text" }],
};
const RESULT = { frames: 3, rotation: 0, first: 2 / 3, first_five: 1, confident: 2, confident_right: 1, median_ms: 700, file: "lab-failures.json",
  failures: [{ file: "1200.jpg", expected: HIT, found: [{ card_id: 1201, name: "Another" }], reason: "ambiguous" }] };

/** The recognition needs large models; here the server's answers are made up. */
async function openLab(page: Page, state: object = {}): Promise<void> {
  await signIn(page);
  await page.route("**/api/v1/scan/lab", (route) => route.fulfill({ json: { available: true, message: "Scanner ready", references: 12_000, building: false, labelled: 2, camera: true, benchmark: null, ...state } }));
  await page.goto("/scan/lab");
  await expect(page.locator("h1")).toHaveText("Scan lab");
}

test("a picture, what the scanner makes of it, and keeping it with the right answer", async ({ page }) => {
  await openLab(page, { benchmark: RESULT });
  const asked: string[] = [];
  let fails = true;
  await page.route("**/api/v1/scan/lab/analyse?*", (route) => {
    asked.push(new URL(route.request().url()).search);
    if (!fails) return route.fulfill({ json: FOUND });
    fails = false;
    return route.abort("connectionreset");
  });
  await page.getByLabel("Choose a picture").setInputFiles(PICTURE);
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(page.getByText("set code missing, 812 ms")).toBeVisible();
  await page.getByRole("radio", { name: "90°" }).first().click({ force: true });
  await expect.poll(() => asked).toEqual(["?rotation=0", "?rotation=0", "?rotation=90"]);
  await expect(page.getByText("DS1B-EN200 is DS18-EN200, corrected")).toBeVisible();
  await page.getByText("Wrong or not sure (1)").click();
  await expect(page.getByText("found Another")).toBeVisible();
  await expect(page.getByText("67%")).toBeVisible();
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  if (process.env["SHOTS"]) await page.screenshot({ path: `${process.env["SHOTS"]}/lab.png`, fullPage: true });
  let kept = "";
  await page.route("**/api/v1/scan/lab/labels?*", (route) => {
    kept = new URL(route.request().url()).search;
    return route.fulfill({ status: 201, json: { file: "1200.jpg", labelled: 3 } });
  });
  await page.getByRole("button", { name: "Keep picture" }).click();
  await expect(page.getByRole("button", { name: "Kept" })).toBeDisabled();
  expect(kept).toBe("?card_id=1200&rotation=90");
});

test("without the scanner it says why, and the benchmark needs pictures", async ({ page }) => {
  await openLab(page, { available: false, message: "Photo scanning needs torch" });
  await expect(page.getByText("Photo scanning needs torch")).toBeVisible();
  await openLab(page, { labelled: 0 });
  await expect(page.getByRole("button", { name: "Run" })).toBeDisabled();
});

/** A camera made of a drawing; the recording of it is a real one, and so is the server that keeps it. */
async function drawnCamera(page: Page): Promise<void> {
  await page.addInitScript(() => {
    // oxlint-disable-next-line unicorn/consistent-function-scoping -- all of this runs in the page
    const getUserMedia = () => {
      const canvas = Object.assign(document.createElement("canvas"), { width: 640, height: 480 });
      const context = canvas.getContext("2d")!;
      let tick = 0;
      setInterval(() => {
        context.fillStyle = `hsl(${(tick += 7) % 360} 60% 50%)`;
        context.fillRect(0, 0, 640, 480);
      }, 40);
      return Promise.resolve(canvas.captureStream(25));
    };
    Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: Object.assign(new EventTarget(), { getUserMedia, enumerateDevices: () => Promise.resolve([]) }) });
  });
}

const CHUNKS = "**/api/v1/scan/lab/recordings/*/chunks";
const END = /recordings\/[0-9a-f]+\/end$/;

test.describe("the camera", () => {
  test.describe.configure({ mode: "serial" }); // one recording at a time

  test("a recording over a slow line that loses an answer, with a picture taken meanwhile", async ({ page }) => {
    await drawnCamera(page);
    await openLab(page);
    let asked = "";
    await page.route("**/api/v1/scan/lab/analyse?*", (route) => {
      asked = new URL(route.request().url()).search;
      return route.fulfill({ json: FOUND });
    });
    const sent: number[] = [];
    await page.route(CHUNKS, async (route) => {
      sent.push((route.request().postDataJSON() as { sequence: number }).sequence);
      await new Promise((resolve) => setTimeout(resolve, 150));
      if (sent.length !== 2) return route.continue();
      await route.fetch(); // it arrives, but the answer is lost
      return route.abort("connectionreset");
    });
    await page.getByRole("button", { name: "Open camera" }).click();
    await page.getByRole("button", { name: "Record", exact: true }).click();
    await expect(page.getByText(/^Recording 0:0[2-9].*640 × 480.*MB/)).toBeVisible();
    await page.getByRole("button", { name: "Take picture" }).click();
    await expect(page.getByText("set code missing")).toBeVisible();
    expect(asked).toMatch(/rotation=0&recording=[0-9a-f]{32}&browser_ms=\d+/);
    await expectAccessible(page);
    await expectNoSidewaysScroll(page);
    if (process.env["SHOTS"]) await page.screenshot({ path: `${process.env["SHOTS"]}/camera.png` });
    const ended = page.waitForResponse(END);
    await page.getByRole("button", { name: "Stop recording" }).click();
    expect(await (await ended).json()).toMatchObject({ complete: true, reason: "stop" });
    await expect(page.locator(".toast-text")).toHaveText(/^Saved in recordings\/[0-9a-f]{32}$/);
    expect(sent.slice(0, 4)).toEqual([0, 1, 1, 2]);
  });

  test("leaving the page ends a recording properly, closing the tab ends it too", async ({ page, context }) => {
    test.setTimeout(120_000);
    await drawnCamera(page);
    await openLab(page);
    await page.getByRole("button", { name: "Open camera" }).click();
    await page.getByRole("button", { name: "Record", exact: true }).click();
    await expect(page.getByText(/^Recording 0:0[1-9]/)).toBeVisible();
    const ended = page.waitForResponse(END);
    await page.getByRole("link", { name: "Home" }).first().click();
    expect(await (await ended).json()).toMatchObject({ complete: true });

    const other = await context.newPage();
    await drawnCamera(other);
    await openLab(other);
    await other.getByRole("button", { name: "Open camera" }).click();
    await other.getByRole("button", { name: "Record", exact: true }).click();
    await expect(other.getByText(/^Recording 0:0[1-9]/)).toBeVisible();
    await other.close({ runBeforeUnload: false });
    // The next one can start: nothing holds the place any more.
    await openLab(page);
    await page.getByRole("button", { name: "Open camera" }).click();
    await expect(async () => {
      await page.getByRole("button", { name: "Record", exact: true }).click();
      await expect(page.getByRole("button", { name: "Stop recording" })).toBeVisible({ timeout: 1_000 });
    }).toPass({ timeout: 75_000 });
    await page.getByRole("button", { name: "Stop recording" }).click();
    await expect(page.locator(".toast-text")).toHaveText(/^Saved in/);
  });

  test("if the server knows the recording no more, it says so, and the next one can start", async ({ page }) => {
    await drawnCamera(page);
    await openLab(page);
    await page.route(CHUNKS, (route) => route.fulfill({ status: 404, json: { detail: "This recording has ended.", code: "not_found" } }));
    await page.getByRole("button", { name: "Open camera" }).click();
    const started = page.waitForResponse((response) => response.url().endsWith("/recordings"));
    await page.getByRole("button", { name: "Record", exact: true }).click();
    const { id } = (await (await started).json()) as { id: string };
    await expect(page.locator(".toast-text")).toHaveText(`The recording is not complete. This recording has ended. What arrived is in recordings/${id}`);
    await page.waitForTimeout(1_200); // a late piece of video must not bring it back
    await expect(page.getByRole("button", { name: "Record", exact: true })).toBeVisible();
    await page.request.post(`/api/v1/scan/lab/recordings/${id}/end`, { data: { reason: "stop" }, headers: { "X-OpenYuGi-Client": "web" } });
  });

  test("the present picture is shared until Stop, and only one page shares", async ({ page }) => {
    await drawnCamera(page);
    await openLab(page);
    const shown = page.waitForRequest((request) => request.method() === "PUT" && Boolean((request.postDataJSON() as { image: string | null }).image?.startsWith("data:image/jpeg;base64,")));
    await page.getByRole("button", { name: "Open camera" }).click();
    await page.getByRole("button", { name: "Share picture" }).click();
    expect((await (await shown).response())?.status()).toBe(204);
    expect((await page.request.post("/api/v1/scan/lab/picture", { headers: { "X-OpenYuGi-Client": "web" } })).status()).toBe(409);
    const gone = page.waitForResponse((response) => response.request().method() === "DELETE");
    await page.getByRole("button", { name: "Stop sharing" }).click();
    expect((await gone).status()).toBe(204);
  });

  test("without the private folder nothing can be recorded, and it says how", async ({ page }) => {
    await drawnCamera(page);
    await openLab(page, { camera: false });
    await page.getByRole("button", { name: "Open camera" }).click();
    await expect(page.getByText("To record, make the private folder")).toBeVisible();
    await expect(page.getByRole("button", { name: "Record", exact: true })).toHaveCount(0);
  });
});
