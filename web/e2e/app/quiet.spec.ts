import { expect, type Page } from "@playwright/test";

import { test } from "../quiet";

/** How loud a tone is at the end of the line. Worked out by the browser, never played. */
const loudness = (page: Page) => page.evaluate(async () => {
  const audio = new OfflineAudioContext(1, 4410, 44_100);
  const tone = audio.createOscillator();
  const volume = audio.createGain();
  tone.connect(volume).connect(audio.destination);
  tone.start();
  return Math.max(...(await audio.startRendering()).getChannelData(0));
});

test("no test can be heard, not even in a second browser", async ({ page, browser }) => {
  await page.goto("/");
  expect(await loudness(page)).toBe(0);
  const other = await (await browser.newContext()).newPage();
  await other.goto("/");
  expect(await loudness(other)).toBe(0);
  await other.context().close();
});
