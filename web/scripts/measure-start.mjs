// How long a phone needs until the first cards and the first search, with and without loading parts ahead.
//   DEMO_CARDS=14000 python e2e/server.py      (after `vite build --mode e2e`)
//   node scripts/measure-start.mjs
// The simulated phone: 390 x 844, processor slowed 4 times, 20 ms round trip, 50 Mbit/s. Medians, empty cache.
import { chromium, devices } from "@playwright/test";

const RUNS = 9;
const ADDRESS = `http://127.0.0.1:${process.env.WEB_TEST_PORT ?? "8110"}`;
const browser = await chromium.launch();

const median = (values) => values.toSorted((a, b) => a - b)[Math.floor(values.length / 2)];

/** `early`: open the search right after the first pictures. Otherwise wait until everything ahead is loaded. */
async function run({ ahead, early }) {
  const context = await browser.newContext({ ...devices["Desktop Chrome"], viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true, baseURL: ADDRESS });
  await context.request.post("/api/v1/session", { data: { username: "admin", password: "admin" }, headers: { "X-OpenYuGi-Client": "web" } });
  const page = await context.newPage();
  if (!ahead) await page.addInitScript(() => (window.requestIdleCallback = () => 0));
  const devtools = await context.newCDPSession(page);
  await devtools.send("Network.enable");
  await devtools.send("Network.emulateNetworkConditions", { offline: false, latency: 20, downloadThroughput: 50e6 / 8, uploadThroughput: 50e6 / 8 });
  await devtools.send("Emulation.setCPUThrottlingRate", { rate: 4 });

  await page.goto("/dev/components?part=library", { waitUntil: "commit" });
  // Measured in the page itself: the first tile, and the moment every picture in view is there.
  const cards = await page.evaluate(
    () =>
      new Promise((resolve) => {
        let first;
        const look = () => {
          const pictures = [...document.querySelectorAll(".tile img")].filter((image) => image.getBoundingClientRect().top < window.innerHeight);
          if (pictures.length > 0) first ??= performance.now();
          if (first !== undefined && pictures.every((image) => image.complete && image.naturalWidth > 0)) resolve({ first, pictures: performance.now() });
          else requestAnimationFrame(look);
        };
        look();
      }),
  );
  if (!early) await page.waitForTimeout(3000);
  const search = await page.evaluate(
    () =>
      new Promise((resolve) => {
        const start = performance.now();
        const times = {};
        const look = () => {
          const now = performance.now() - start;
          if (document.querySelector(".waiting, .dialog")) times.reaction ??= now;
          const field = document.querySelector(".dialog input[role=combobox]");
          if (field && times.field === undefined) {
            times.field = now;
            Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(field, "azure knight");
            field.dispatchEvent(new Event("input", { bubbles: true }));
          }
          if (document.querySelector(".search-item")) resolve({ ...times, result: performance.now() - start });
          else requestAnimationFrame(look);
        };
        document.querySelector('.top button[aria-label="Search"]').click();
        look();
      }),
  );
  await context.close();
  return { "first card": cards.first, "all pictures in view": cards.pictures, "search: reaction": search.reaction, "search: field": search.field, "search: first result": search.result };
}

const SETTINGS = {
  "parts loaded ahead, search at once": { ahead: true, early: true },
  "nothing loaded ahead, search at once": { ahead: false, early: true },
  "parts loaded ahead, search after 3 s": { ahead: true, early: false },
  "nothing loaded ahead, search after 3 s": { ahead: false, early: false },
};
// In turns, so that whatever else the computer does meets all settings alike.
const runs = Object.fromEntries(Object.keys(SETTINGS).map((name) => [name, []]));
for (let index = 0; index < RUNS; index += 1) {
  for (const [name, setting] of Object.entries(SETTINGS)) runs[name].push(await run(setting));
}
for (const [name, all] of Object.entries(runs)) {
  console.log(`${name}: ${Object.keys(all[0]).map((key) => `${key} ${Math.round(median(all.map((times) => times[key])))} ms`).join(", ")}`);
}
await browser.close();
