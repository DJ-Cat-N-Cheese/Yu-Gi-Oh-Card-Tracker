import { expect, type Page } from "@playwright/test";

import { test } from "../quiet";
import { fakeCamera } from "../scan/fakeCamera";
import { expectAccessible, expectNoSidewaysScroll, signIn } from "./helpers";

declare const Buffer: { from: (text: string, kind?: string) => never }; // no Node types are installed
declare const process: { env: Record<string, string | undefined> };

const DOT = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==";
const PICTURE = { name: "card.png", mimeType: "image/png", buffer: Buffer.from(DOT, "base64") };
const HIT = { card_id: 1200, name: "Ashen Guardian 200", score: 0.91 };
const FOUND = {
  card_found: true, name: HIT.name, card_id: 1200, set_code: "DS18-EN200", sure: false, reason: "set_code_missing", total_ms: 812.4,
  pictures: [{ title: "Card found", image: `data:image/png;base64,${DOT}` }, { title: "Artwork", image: `data:image/png;base64,${DOT}` },
    { title: "Set code", image: "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='600' height='40'%3E%3C/svg%3E" }],
  text: { set_code: "DS18-EN200", name: null, passcode: null, raw: "a very long text without any space ".repeat(8) },
  readings: [{ kind: "set_code", read: "DS1B-EN200", status: "corrected", value: "DS18-EN200", options: ["DS18-EN200"] }],
  methods: [{ method: "Artwork", top: [HIT], confident: true, ms: 40.2, detail: null }, { method: "Name", top: [], confident: false, ms: 3, detail: "no text" }],
  readers: [{ reader: "accurate", ms: 120, error: null, lines: [{ text: "ASHEN GUARDIAN", confidence: 0.934 }] }, { reader: "doctr", ms: null, error: "It did not answer.", lines: [] }],
};
const RESULT = { frames: 3, rotation: 0, first: 2 / 3, first_five: 1, confident: 2, confident_right: 1, median_ms: 700, file: "lab-failures.json",
  failures: [{ file: "1200.jpg", expected: HIT, found: [{ card_id: 1201, name: "Another" }], reason: "ambiguous" }] };

/** The recognition needs large models; here the server's answers are made up. */
const labSays = (page: Page, state: object = {}): Promise<unknown> =>
  page.route("**/api/v1/scan/lab", (route) => route.fulfill({ json: { available: true, message: "Scanner ready", references: 12_000, building: false, labelled: 2, cards: 0, cards_without_picture: 0, camera: true, benchmark: null, ...state } }));

/** Before the page is opened. What it returns tells the page news of a job, as the server does. */
async function liveJobs(page: Page): Promise<(job: object) => Promise<void>> {
  let send: ((job: object) => void) | undefined;
  await page.routeWebSocket(/\/api\/v1\/live/, (socket) => {
    const server = socket.connectToServer();
    socket.onMessage((message) => server.send(message));
    server.onMessage((message) => {
      const { seq } = JSON.parse(String(message)) as { seq: number };
      send = (data) => socket.send(JSON.stringify({ topic: "jobs", type: "changed", seq, data }));
      socket.send(message);
    });
  });
  return async (job) => {
    await expect.poll(() => send !== undefined).toBe(true);
    send!(job);
  };
}

async function openLab(page: Page, state: object = {}): Promise<void> {
  await signIn(page);
  await labSays(page, state);
  await page.goto("/scan/lab");
  await expect(page.locator("h1")).toHaveText("Scan lab");
}

test("the lab offers the camera even when the browser has no camera API", async ({ page }) => {
  await page.addInitScript(() => Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: undefined }));
  await openLab(page);
  await expect(page.getByRole("button", { name: "Open camera" })).toBeVisible();
  await expect(page.getByText("Try HTTPS or localhost")).toHaveCount(0);
  await page.getByRole("button", { name: "Open camera" }).click();
  await expect(page.getByText("Live camera unavailable at this address.")).toBeVisible();
  await expect(page.getByText("Try HTTPS or localhost")).toBeVisible();
  await expect(page.getByText("The browser does not allow the camera.")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Open camera" })).toBeEnabled();
  await expect(page.getByLabel("Choose a picture")).toBeAttached();
});

test("the lab gives permission guidance only after the browser refuses the camera", async ({ page }) => {
  await fakeCamera(page, { refuse: "NotAllowedError" });
  await openLab(page);
  await expect(page.getByRole("button", { name: "Open camera" })).toBeVisible();
  expect(await page.evaluate(() => window.fakeCamera.asked)).toBe(0);
  await page.getByRole("button", { name: "Open camera" }).click();
  await expect(page.getByText("The browser does not allow the camera.")).toBeVisible();
  await expect(page.getByText("Try HTTPS or localhost")).toHaveCount(0);
  expect(await page.evaluate(() => window.fakeCamera.asked)).toBe(1);
  await expect(page.getByLabel("Choose a picture")).toBeAttached();
});

test("a picture, what the scanner makes of it, and keeping it with the right answer", async ({ page }) => {
  await openLab(page, { benchmark: RESULT });
  const asked: string[] = [];
  let fails = true;
  await page.route("**/api/v1/scan/lab/analyse?*", (route) => {
    asked.push(new URL(route.request().url()).search);
    if (!fails) return route.fulfill({ json: FOUND });
    fails = false;
    return route.fulfill({ status: 500, json: { detail: "It stopped." } });
  });
  await page.getByLabel("Choose a picture").setInputFiles(PICTURE);
  await expect(page.getByText("It stopped.")).toBeVisible();
  await page.getByRole("button", { name: "Try again" }).click();
  await expect(page.getByText("set code missing, 812 ms")).toBeVisible();
  // One line of print is high enough to be read.
  const strip = page.locator(".lab-pictures figure").filter({ hasText: "Set code" }).locator("img");
  await expect.poll(async () => (await strip.boundingBox())?.height).toBeGreaterThanOrEqual(32);
  await page.getByRole("radio", { name: "90°" }).first().click({ force: true });
  await expect.poll(() => asked).toEqual(["?rotation=0", "?rotation=0", "?rotation=90"]);
  await expect(page.getByText("DS1B-EN200 is DS18-EN200, corrected")).toBeVisible();
  await expect(page.getByRole("list", { name: "Accurate" }).getByRole("listitem")).toHaveText(/ASHEN GUARDIAN.*93%/);
  await expect(page.getByText("It did not answer.")).toBeVisible();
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

test("a picture that got lost on the way is sent again by itself once the server answers", async ({ page }) => {
  await openLab(page);
  let sent = 0;
  await page.route("**/api/v1/scan/lab/analyse?*", (route) => (sent++ ? route.fulfill({ json: FOUND }) : route.abort("connectionreset")));
  await page.getByLabel("Choose a picture").setInputFiles(PICTURE);
  await expect(page.getByText("set code missing, 812 ms")).toBeVisible();
  expect(sent).toBe(2);
});

test("card pictures are read again, once, with their progress, and damaged ones are named", async ({ page }) => {
  const run = { id: "r1", kind: "scan_pictures", title: "Reading card pictures", step: null, done: 40, total: 12_000, counts: {}, error: null, can_cancel: true, started_at: null, ended_at: null };
  let jobs: object[] = [];
  let asked = 0;
  const tell = await liveJobs(page);
  await page.route("**/api/v1/jobs", (route) => route.fulfill({ json: { jobs } }));
  await openLab(page, { unusable_pictures: 0, unusable: [] });
  const state = { available: true, message: "Scanner ready", references: 12_000, building: true, labelled: 2, cards: 0, cards_without_picture: 0, camera: true, benchmark: null };
  await page.route("**/api/v1/scan/lab/index", (route) => {
    asked += 1;
    jobs = [{ ...run, state: "running" }];
    return route.fulfill({ status: 202, json: state });
  });
  const section = page.getByRole("region", { name: "Card pictures to compare with" });
  await expect(section.getByText("The scanner can use all of them.")).toBeVisible();
  await section.getByRole("button", { name: "Read again" }).click();
  await expect(section.getByText("40 of 12,000")).toBeVisible();
  await section.locator("button[aria-busy=true]").click();
  expect(asked).toBe(1);
  await labSays(page, { unusable_pictures: 1, unusable: [{ card_id: 1200, name: "Ashen Guardian", score: null }] });
  const done = { ...run, state: "done", done: 12_000, can_cancel: false, ended_at: "2026-01-02T10:00:00+00:00" };
  jobs = [done];
  await tell(done); // no reload; `building` was never true here, as on a second device
  await section.getByText("Damaged or empty (1)").click();
  await expect(section.getByText("1200.jpg")).toBeVisible();
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  if (process.env["SHOTS"]) await page.screenshot({ path: `${process.env["SHOTS"]}/pictures.png`, fullPage: true });
});

test("the result of the benchmark appears when it has ended, without a reload", async ({ page }) => {
  const run = { id: "b1", kind: "scan_lab", title: "Scan lab benchmark", step: null, done: 1, total: 3, counts: {}, error: null, can_cancel: true, started_at: null, ended_at: null };
  let job: object | undefined;
  const tell = await liveJobs(page);
  await page.route("**/api/v1/jobs", (route) => route.fulfill({ json: { jobs: job ? [job] : [] } }));
  await openLab(page);
  await page.route("**/api/v1/scan/lab/benchmark", (route) => {
    job = { ...run, state: "running" };
    return route.fulfill({ status: 202, json: job });
  });
  const section = page.getByRole("region", { name: "Benchmark" });
  await section.getByRole("button", { name: "Run" }).click();
  await expect(section.getByText("1 of 3")).toBeVisible();
  await labSays(page, { benchmark: RESULT });
  job = { ...run, state: "done", done: 3, can_cancel: false, ended_at: "2026-01-02T10:00:00+00:00" };
  await tell(job);
  await expect(section.getByText("67%")).toBeVisible();
  await expect(section.getByText("Wrong or not sure (1)")).toBeVisible();
});

test("without the scanner it says why, and the benchmark needs pictures", async ({ page }) => {
  await openLab(page, { available: false, message: "Photo scanning needs torch" });
  await expect(page.getByText("Photo scanning needs torch")).toBeVisible();
  await openLab(page, { labelled: 0 });
  await expect(page.getByRole("button", { name: "Run" })).toBeDisabled();
});

test("the last decisions of the camera, its limits, and cards without a picture", async ({ page }) => {
  const limit = { name: "SLOW", label: "Seconds between pictures", low: 0.5, high: 10, step: 0.5, default: 2, value: 2 };
  const answer = (value: number) => ({ json: {
    decisions: [
      { at: "2026-01-02T10:00:01+00:00", used: false, reason: "no_card", card: null, measured: { sharpness: 12.5 } },
      { at: "2026-01-02T10:00:00+00:00", used: true, reason: null, card: "Ashen Guardian 200", measured: {} },
    ],
    log: [{ at: "2026-01-02T10:00:00+00:00", text: "Picture abc123: reading, 210 kB", bad: false }, { at: "2026-01-02T10:00:01+00:00", text: "The disk is slow", bad: true }],
    limits: [{ ...limit, value }],
  } });
  let value = 2;
  await page.route("**/api/v1/scan/lab/scanner", (route) => route.fulfill(answer(value)));
  await page.route("**/api/v1/scan/lab/limits/SLOW", (route) => {
    value = (route.request().postDataJSON() as { value: number | null }).value ?? 2;
    return route.fulfill(answer(value));
  });
  await openLab(page, { cards: 14_000, cards_without_picture: 1_200 });
  await expect(page.getByText("1,200 of 14,000 cards have no picture here")).toBeVisible();
  await expect(page.getByText(/no card, sharpness 12.5/)).toBeVisible();
  await page.getByText("Log", { exact: true }).click();
  await expect(page.getByRole("list", { name: "Log" }).getByRole("listitem")).toHaveText([/reading, 210 kB/, /The disk is slow/]);
  const field = page.getByRole("spinbutton", { name: "Seconds between pictures" });
  const set = page.getByRole("button", { name: "Set", exact: true });
  await field.fill("11");
  await expect(set).toBeDisabled();
  await field.fill("3.5");
  await set.click();
  await expect(page.getByRole("button", { name: "Reset" })).toBeVisible();
  expect(value).toBe(3.5);
  await expectAccessible(page);
  await expectNoSidewaysScroll(page);
  if (process.env["SHOTS"]) await page.screenshot({ path: `${process.env["SHOTS"]}/scanner.png`, fullPage: true });
  await page.getByRole("button", { name: "Reset" }).click();
  await expect(field).toHaveValue("2");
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

/** The server has one recording and one shared picture at a time, and another browser's tests may hold it: until it is free. */
async function press(page: Page, name: string, then: string): Promise<void> {
  const next = page.getByRole("button", { name: then });
  await expect(async () => {
    // On a busy machine an earlier press may have worked only after its second was over.
    if (!(await next.isVisible())) await page.getByRole("button", { name, exact: true }).click({ timeout: 1_000 });
    await expect(next).toBeVisible({ timeout: 1_000 });
  }).toPass({ timeout: 90_000 });
}

/** WebKit on Linux has no recorder for video. What the page says then has a test of its own. */
const needsRecorder = async (page: Page) =>
  test.skip(!(await page.evaluate(() => typeof MediaRecorder !== "undefined" && ["video/webm;codecs=vp8", "video/webm", "video/mp4"].some((type) => MediaRecorder.isTypeSupported(type)))), "this browser cannot record video");

test.describe("the camera", () => {
  test.describe.configure({ mode: "serial", timeout: 120_000 }); // one recording at a time

  test("a recording over a slow line that loses an answer, with a picture taken meanwhile", async ({ page }) => {
    await drawnCamera(page);
    await openLab(page);
    await needsRecorder(page);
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
    await press(page, "Record", "Stop recording");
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
    await drawnCamera(page);
    await openLab(page);
    await needsRecorder(page);
    await page.getByRole("button", { name: "Open camera" }).click();
    await press(page, "Record", "Stop recording");
    await expect(page.getByText(/^Recording 0:0[1-9]/)).toBeVisible();
    const ended = page.waitForResponse(END);
    await page.getByRole("link", { name: "Home" }).first().click();
    expect(await (await ended).json()).toMatchObject({ complete: true });

    const other = await context.newPage();
    await drawnCamera(other);
    await openLab(other);
    await other.getByRole("button", { name: "Open camera" }).click();
    await press(other, "Record", "Stop recording");
    await expect(other.getByText(/^Recording 0:0[1-9]/)).toBeVisible();
    await other.close({ runBeforeUnload: false });
    // The next one can start: nothing holds the place any more.
    await openLab(page);
    await page.getByRole("button", { name: "Open camera" }).click();
    await press(page, "Record", "Stop recording");
    await page.getByRole("button", { name: "Stop recording" }).click();
    await expect(page.locator(".toast-text")).toHaveText(/^Saved in/);
  });

  test("if the server knows the recording no more, it says so, and the next one can start", async ({ page }) => {
    await drawnCamera(page);
    await openLab(page);
    await needsRecorder(page);
    await page.route(CHUNKS, (route) => route.fulfill({ status: 404, json: { detail: "This recording has ended.", code: "not_found" } }));
    await page.getByRole("button", { name: "Open camera" }).click();
    let id = "";
    await expect(async () => {
      const started = page.waitForResponse((response) => response.url().endsWith("/recordings"), { timeout: 2_000 });
      await page.getByRole("button", { name: "Record", exact: true }).click({ timeout: 1_000 });
      ({ id = "" } = (await (await started).json()) as { id?: string });
      expect(id).not.toBe("");
    }).toPass({ timeout: 90_000 });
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
    await press(page, "Share picture", "Stop sharing");
    expect((await (await shown).response())?.status()).toBe(204);
    expect((await page.request.post("/api/v1/scan/lab/picture", { headers: { "X-OpenYuGi-Client": "web" } })).status()).toBe(409);
    const gone = page.waitForResponse((response) => response.request().method() === "DELETE");
    await page.getByRole("button", { name: "Stop sharing" }).click();
    expect((await gone).status()).toBe(204);
  });

  test("a browser that cannot record says so, and still takes pictures", async ({ page }) => {
    await page.addInitScript(() => Reflect.deleteProperty(window, "MediaRecorder"));
    await drawnCamera(page);
    await openLab(page);
    await page.getByRole("button", { name: "Open camera" }).click();
    await expect(page.getByRole("button", { name: "Take picture" })).toBeVisible();
    await expect(page.getByText("This browser cannot record video.")).toBeVisible();
    await expect(page.getByRole("button", { name: "Record", exact: true })).toHaveCount(0);
    await expectAccessible(page);
  });

  test("without the private folder nothing can be recorded, and it says how", async ({ page }) => {
    await drawnCamera(page);
    await openLab(page, { camera: false });
    await page.getByRole("button", { name: "Open camera" }).click();
    await expect(page.getByText("To record, make the private folder")).toBeVisible();
    await expect(page.getByRole("button", { name: "Record", exact: true })).toHaveCount(0);
  });
});
