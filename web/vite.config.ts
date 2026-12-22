import react from "@vitejs/plugin-react";
import type { Plugin } from "vite";
import { defineConfig } from "vitest/config";

declare const process: { env: Record<string, string | undefined> }; // no Node types are installed

// The server the development pages talk to: `python main.py --port 8110 --no-browser`, or the port in WEB_TEST_PORT.
const SERVER = `http://127.0.0.1:${process.env.WEB_TEST_PORT ?? "8110"}`;

/**
 * The router comes with much that this app does not use, and all of it would be in the first load:
 * - It names its components for the developer tools (`Form.displayName = ...`), and that alone keeps every unused one.
 * - Forms, fetchers, redirects of loaders, route discovery, rendering on the server and measuring are parts of one large function. Pages load and save with
 *   TanStack Query (`useChange`), so these parts are never called; should one be, it says that it is not there.
 */
const UNUSED = {
  "router/router.js": ["handleAction", "handleFetcherAction", "handleFetcherLoader", "fetch", "discoverRoutes", "startRedirectNavigation"],
  "lib/hooks.js": ["RSCErrorHandler"],
  "dom/lib.js": ["deserializeErrors"],
  "router/instrumentation.js": ["getRouteInstrumentationUpdates", "instrumentClientSideRouter"],
};
const left: Record<string, number> = {};
const unusedRouterParts: Plugin = {
  name: "unused-router-parts",
  apply: "build",
  buildStart() {
    for (const file of ["names", ...Object.keys(UNUSED)]) left[file] = 0;
  },
  transform: {
    filter: { id: /\/react-router\/dist\// },
    handler(code, id) {
      const names = /^\w+\.displayName = "\w+";$/gm;
      left["names"]! += code.match(names)?.length ?? 0;
      let kept = code.replace(names, "").replace(/= (React(?:\$\d)?\.(?:forwardRef|createContext|memo)\()/g, "= /* @__PURE__ */ $1");
      for (const [file, functions] of Object.entries(UNUSED)) {
        if (!id.endsWith(file)) continue;
        for (const name of functions) {
          kept = kept.replace(new RegExp(`^(\\t?)((?:async )?function ${name}\\()[^]*?^\\1}$`, "m"), (_, indent: string, head: string) => {
            left[file]! += 1;
            return `${indent}${head}) { throw new Error("${name}: left out, see vite.config.ts"); }`;
          });
        }
      }
      return { code: kept, map: null };
    },
  },
  buildEnd(error) {
    const isWhole = left["names"]! > 0 && Object.entries(UNUSED).every(([file, functions]) => left[file] === functions.length);
    if (!error && !isWhole) this.error(`unused-router-parts no longer finds its places in react-router (${JSON.stringify(left)}). Adapt it, or everything unused is loaded first.`);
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
