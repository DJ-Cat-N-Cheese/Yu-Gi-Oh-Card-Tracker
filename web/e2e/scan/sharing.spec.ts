import { expect, type Page } from "@playwright/test";

import { openSignedIn } from "../app/helpers";
import { fakeCamera } from "./fakeCamera";
import { test } from "./session"; // these tests hold the camera, and only one device can

const view = (page: Page) => page.getByRole("region", { name: "Camera" });
const asked = (page: Page) => page.evaluate(() => window.fakeCamera.asked);

async function share(page: Page): Promise<void> {
  await page.getByRole("button", { name: "Scan settings" }).click();
  await page.getByText("Diagnostics", { exact: false }).first().click();
  const window = page.getByRole("dialog");
  await expect(async () => {
    const stop = window.getByRole("button", { name: "Stop sharing" });
    // On a slow computer the press before may have counted, though it took too long.
    if (!(await stop.isVisible())) await window.getByRole("button", { name: "Share picture" }).click({ timeout: 1000 });
    await expect(stop).toBeVisible({ timeout: 1000 });
  }).toPass({ timeout: 60_000 }); // another test may share
}

/** Only a press switches the camera or the sharing on: not the plug, not switching off and on, not a new load. */
test("a camera and a shared picture never start by themselves", async ({ page }) => {
  await fakeCamera(page);
  await openSignedIn(page, "/scan");
  expect(await asked(page)).toBe(0);
  await page.getByRole("button", { name: "Start scanning" }).click();
  await share(page);
  const removed = page.waitForRequest((request) => request.method() === "DELETE" && request.url().includes("/scan/lab/picture/"));
  await page.getByRole("dialog").getByRole("button", { name: "Done" }).click();
  await expect(view(page).getByText("Sharing the picture")).toBeVisible();
  await page.evaluate(() => window.fakeCamera.unplug());
  await expect(view(page).getByText("Camera gone")).toBeVisible();
  await removed;
  const sent: string[] = [];
  page.on("request", (request) => void (request.url().includes("/scan/lab/picture") && sent.push(request.method())));
  await page.evaluate(() => navigator.mediaDevices.dispatchEvent(new Event("devicechange")));
  await page.waitForTimeout(1200);
  expect(await asked(page)).toBe(1);
  await view(page).getByRole("button", { name: "Try again" }).click();
  await expect.poll(() => asked(page)).toBe(2);
  await page.waitForTimeout(1200);
  await expect(view(page).getByText("Sharing the picture")).toHaveCount(0);
  expect(sent).toEqual([]);
  await page.reload();
  await expect(page.getByRole("button", { name: "Start scanning" })).toBeVisible();
  await page.waitForTimeout(600);
  expect(await asked(page)).toBe(0);
});

test("sharing is ended on the camera picture", async ({ page }) => {
  await fakeCamera(page);
  await openSignedIn(page, "/scan");
  await page.getByRole("button", { name: "Start scanning" }).click();
  await share(page);
  await page.getByRole("dialog").getByRole("button", { name: "Done" }).click();
  await view(page).getByRole("button", { name: "Stop sharing" }).click();
  await expect(view(page).getByText("Sharing the picture")).toHaveCount(0);
});
