// Writes the licences of all packages that are part of the built app, beside it. MIT and the like ask for that.
//   node scripts/licences.mjs <folder of the build>
import { existsSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const ALLOWED = new Set(["MIT", "ISC", "0BSD", "BSD-2-Clause", "BSD-3-Clause", "Apache-2.0"]);
const { packages } = JSON.parse(readFileSync("package-lock.json", "utf8"));

const parts = Object.entries(packages)
  .filter(([folder, { dev, devOptional }]) => folder && !dev && !devOptional && existsSync(folder))
  .toSorted(([a], [b]) => (a < b ? -1 : 1))
  .map(([folder, { version, license }]) => {
    const name = folder.slice(folder.lastIndexOf("node_modules/") + "node_modules/".length);
    if (!ALLOWED.has(license)) throw new Error(`${name}: look at the licence "${license}" and decide`);
    const file = readdirSync(folder).find((one) => /^licen[cs]e(\.(md|txt))?$/i.test(one));
    const text = file ? readFileSync(join(folder, file), "utf8").trim() : `Licence: ${license}`;
    return `${name} ${version} (${license})\n\n${text}`;
  });
if (parts.length === 0) throw new Error("No packages found: run it in web/ after npm ci");

const out = join(process.argv[2], "licences.txt");
writeFileSync(out, `OpenYuGi contains these packages.\n\n${parts.join(`\n\n${"-".repeat(80)}\n\n`)}\n`);
console.log(`Licences of ${parts.length} packages: ${out}`);
