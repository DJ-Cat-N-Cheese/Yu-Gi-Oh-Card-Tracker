import { defineConfig, devices } from "@playwright/test";

declare const process: { env: Record<string, string | undefined> }; // no Node types are installed

// Several people or agents can test at once, each with a port of their own: WEB_TEST_PORT=8121 npm run e2e
const ADDRESS = `http://127.0.0.1:${process.env.WEB_TEST_PORT ?? "8110"}`;

const chromium = devices["Desktop Chrome"];
/** Without the film of the page: WebKit on Linux paints without a graphics card, and filming it costs time as well. */
const webkit = { ...devices["Desktop Safari"], trace: { mode: "retain-on-failure", screenshots: false } } as const;
const phone = { viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true };

/** The real server with fictional data in a temporary folder; see e2e/server.py. */
export default defineConfig({
  testDir: "e2e",
  outputDir: "test-results",
  fullyParallel: true,
  workers: 2,
  reporter: "list",
  use: { baseURL: ADDRESS, trace: "retain-on-failure" },
  webServer: { command: "${PYTHON:-python3} e2e/server.py", url: `${ADDRESS}/api/v1/session`, timeout: 60_000, reuseExistingServer: false, gracefulShutdown: { signal: "SIGTERM", timeout: 5_000 } },
  projects: [
    { name: "chromium-390", use: { ...chromium, ...phone } },
    { name: "chromium-820", use: { ...chromium, viewport: { width: 820, height: 1180 } } },
    { name: "chromium-1440", use: { ...chromium, viewport: { width: 1440, height: 900 } } },
    { name: "webkit-390", use: { ...webkit, ...phone } },
    { name: "webkit-1440", use: { ...webkit, viewport: { width: 1440, height: 900 } } },
  ],
});
