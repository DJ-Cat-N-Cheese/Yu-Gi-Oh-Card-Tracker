// Fails if the built app is over a limit (gzip). The limits are a decision, not a guess: see docs/Architecture.md.
//   node scripts/check-size.mjs <folder of the build>
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { gzipSync } from "node:zlib";
import { build } from "vite";

const LIMITS_KB = { "First load": 130, "Frame with the parts loaded ahead": 215, "Base UI, all parts in use": 110 };
/** Loaded when the browser is idle, see app/Shell.tsx. */
const LOADED_AHEAD = ["src/ui/overlays/index.tsx", "src/app/QuickSearchList.tsx"];

const dist = process.argv[2];
const manifest = JSON.parse(readFileSync(join(dist, ".vite/manifest.json"), "utf8"));
const gzip = (code) => gzipSync(code).length / 1000;

/** The files of these entries with everything they import. */
function filesOf(entries, files = new Set()) {
  for (const name of entries) {
    const chunk = manifest[name];
    if (!chunk) throw new Error(`${name} is not a file of its own in the build`);
    if (files.has(chunk.file)) continue;
    files.add(chunk.file);
    for (const style of chunk.css ?? []) files.add(style);
    filesOf(chunk.imports ?? [], files);
  }
  return files;
}
const sizeOf = (entries) => [...filesOf(entries)].reduce((sum, file) => sum + gzip(readFileSync(join(dist, file))), gzip(readFileSync(join(dist, "index.html"))));

/** The same app with the whole library in one file, to see its size alone. */
async function baseUiSize() {
  const { output } = await build({
    logLevel: "silent",
    mode: "e2e", // with /dev/components, which uses every part
    build: {
      write: false,
      rolldownOptions: { output: { codeSplitting: { groups: [{ name: "base-ui", test: /node_modules\/(@base-ui|@floating-ui)\// }] } } },
    },
  });
  const chunk = output.find((file) => file.type === "chunk" && file.name === "base-ui");
  if (!chunk) throw new Error("Base UI was not found in the build");
  return gzip(chunk.code);
}

const sizes = {
  "First load": sizeOf(["index.html"]),
  "Frame with the parts loaded ahead": sizeOf(["index.html", ...LOADED_AHEAD]),
  "Base UI, all parts in use": await baseUiSize(),
};
for (const [name, limit] of Object.entries(LIMITS_KB)) {
  const over = sizes[name] > limit;
  console.log(`${over ? "TOO LARGE " : ""}${name}: ${sizes[name].toFixed(1)} of ${limit} kB gzip`);
  if (over) process.exitCode = 1;
}
