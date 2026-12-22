import react from "@vitejs/plugin-react";
import type { Plugin } from "vite";
import { defineConfig } from "vitest/config";

declare const process: { env: Record<string, string | undefined> }; // no Node types are installed

// The server the development pages talk to: `python main.py --port 8110 --no-browser`, or the port in WEB_TEST_PORT.
const SERVER = `http://127.0.0.1:${process.env.WEB_TEST_PORT ?? "8110"}`;

/**
 * The router names its components for the developer tools (`Form.displayName = ...`), and that alone keeps every
 * unused one in the first load. Without the names, only what the app uses is packed.
 */
let changed = 0;
const unusedRouterParts: Plugin = {
  name: "unused-router-parts",
  apply: "build",
  transform: {
    filter: { id: /\/react-router\/dist\// },
    handler(code) {
      const names = /^\w+\.displayName = "\w+";$/gm;
      changed += code.match(names)?.length ?? 0;
      return { code: code.replace(names, "").replace(/= (React(?:\$\d)?\.(?:forwardRef|createContext|memo)\()/g, "= /* @__PURE__ */ $1"), map: null };
    },
  },
  buildEnd(error) {
    if (!error && changed === 0) this.error("unused-router-parts no longer finds the names in react-router. Adapt it, or everything unused is loaded first.");
  },
};

export default defineConfig(({ mode }) => ({
  plugins: [react(), unusedRouterParts],
  define: {
    // /dev/components: in the development server and the browser tests, never in the release build.
    __DEV_PAGES__: JSON.stringify(mode !== "production"),
  },
  build: {
    outDir: mode === "e2e" ? ".e2e-dist" : "../src/web/dist",
    emptyOutDir: true,
    target: ["chrome111", "firefox115", "safari16.4"],
    assetsInlineLimit: 0,
    modulePreload: { polyfill: false }, // every target but Safari 16 preloads by itself, and that only loads a little later
    // The first file names all others. Without their words it is 0.8 kB smaller; the browser tests look for the words.
    ...(mode === "production" && {
      rolldownOptions: { output: { entryFileNames: "assets/[hash].js", chunkFileNames: "assets/[hash].js", assetFileNames: "assets/[hash][extname]" } },
    }),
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
