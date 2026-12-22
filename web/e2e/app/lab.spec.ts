import { expect, type Page, test } from "@playwright/test";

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
  await page.route("**/api/v1/scan/lab", (route) => route.fulfill({ json: { available: true, message: "Scanner ready", references: 12_000, building: false, labelled: 2, benchmark: null, ...state } }));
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
