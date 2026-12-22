// Fails if the first page load (index.html, its scripts and its styles) is over the budget.
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { gzipSync } from "node:zlib";

const BUDGET_KB = 130;
const dist = process.argv[2];
const html = readFileSync(join(dist, "index.html"), "utf8");
const files = [...html.matchAll(/(?:src|href)="\/(assets\/[^"]+\.(?:js|css))"/g)].map((match) => match[1]);
if (files.length === 0) throw new Error("No scripts found in index.html");

let total = gzipSync(html).length;
for (const file of files) total += gzipSync(readFileSync(join(dist, file))).length;
const size = total / 1000;
console.log(`First load: ${size.toFixed(1)} kB gzip in ${files.length} files (budget ${BUDGET_KB} kB)`);
if (size > BUDGET_KB) process.exit(1);
