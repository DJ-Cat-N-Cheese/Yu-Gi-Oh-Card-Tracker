import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

declare const process: { env: Record<string, string | undefined> }; // no Node types are installed

// The server the development pages talk to: `python main.py --port 8110 --no-browser`, or the port in WEB_TEST_PORT.
const SERVER = `http://127.0.0.1:${process.env.WEB_TEST_PORT ?? "8110"}`;

export default defineConfig(({ mode }) => ({
  plugins: [react()],
  define: {
    // /dev/components: in the development server and the browser tests, never in the release build.
    __DEV_PAGES__: JSON.stringify(mode !== "production"),
  },
  build: {
    outDir: mode === "e2e" ? ".e2e-dist" : "../src/web/dist",
    emptyOutDir: true,
    target: ["chrome111", "firefox115", "safari16.4"],
    assetsInlineLimit: 0,
    manifest: true, // for scripts/check-size.mjs
  },
  server: {
    // The Host header stays, so the server's check of Origin against Host still holds.
    proxy: {
      "/api": { target: SERVER, ws: true },
      "/media": { target: SERVER },
    },
  },
  test: { include: ["src/**/*.test.ts", "scripts/*.test.mjs"], environment: "node" },
}));
