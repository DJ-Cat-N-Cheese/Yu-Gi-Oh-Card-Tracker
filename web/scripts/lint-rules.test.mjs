// The linter keeps the areas apart. One file per line below, checked with the real configuration.
import { execFileSync } from "node:child_process";
import { cpSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { afterAll, beforeAll, expect, test } from "vitest";

const web = resolve(import.meta.dirname, "..");
const FORBIDDEN = [
  ["areas/decks", "../cards"],
  ["areas/decks", "../cards/CollectionPage"],
  ["areas/decks", "../../areas/cards/CollectionPage"],
  ["areas/decks", "../../app/router"],
  ["areas/decks", "@base-ui/react/menu"],
  ["areas/decks", "@dnd-kit/core"],
  ["app", "../areas/cards/CollectionPage"],
  ["app", "@base-ui/react/menu"],
  ["data", "../areas/cards"],
  ["data", "../app/router"],
  ["ui", "../app/router"],
  ["ui/chart", "../../areas/cards"],
  ["ui", "@dnd-kit/core"],
  ["ui/dnd", "@base-ui/react/menu"],
];
const ALLOWED = [
  ["areas/decks", "./DeckPage"],
  ["areas/decks", "../../ui/Button"],
  ["areas/decks", "../../ui/chart/PriceChart"],
  ["areas/decks", "../../data/session"],
  ["areas/decks", "../../api/client"],
  ["app", "../areas/cards"],
  ["ui", "../data/money"],
  ["ui/overlays", "@base-ui/react/menu"],
  ["ui/dnd", "@dnd-kit/core"],
];

let folder;
let report = "";
const file = (kind, index, form) => `${kind}${index}${form}.ts`;

beforeAll(() => {
  folder = mkdtempSync(join(tmpdir(), "openyugi-lint-"));
  cpSync(join(web, ".oxlintrc.json"), join(folder, ".oxlintrc.json"));
  for (const [kind, list] of [["forbidden", FORBIDDEN], ["allowed", ALLOWED]]) {
    list.forEach(([where, from], index) => {
      for (const [form, text] of [["Named", `export { x } from "${from}";\n`], ["Import", `import { x } from "${from}";\nexport const y = x;\n`]]) {
        const path = join(folder, "src", where, file(kind, index, form));
        mkdirSync(dirname(path), { recursive: true });
        writeFileSync(path, text);
      }
    });
  }
  try {
    report = execFileSync(join(web, "node_modules/.bin/oxlint"), ["-f", "unix", "src"], { cwd: folder, encoding: "utf8" });
  } catch (error) {
    report = error.stdout;
  }
});
afterAll(() => rmSync(folder, { recursive: true }));

test.each(FORBIDDEN.map((entry, index) => [...entry, index]))("%s must not import %s", (_where, _from, index) => {
  for (const form of ["Named", "Import"]) expect(report).toContain(`/${file("forbidden", index, form)}:`);
});

test("everything else is allowed", () => {
  expect(report.split("\n").filter((line) => line.includes("allowed"))).toEqual([]);
});
