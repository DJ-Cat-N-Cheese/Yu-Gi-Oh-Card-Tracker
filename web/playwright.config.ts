import { defineConfig, devices } from "@playwright/test";

const ADDRESS = "http://127.0.0.1:8110";

const chromium = devices["Desktop Chrome"];
const webkit = devices["Desktop Safari"];
const phone = { viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true };

/** The real server with fictional data in a temporary folder; see e2e/server.py. */
export default defineConfig({
  testDir: "e2e",
  outputDir: "test-results",
  fullyParallel: true,
  workers: 3,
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
