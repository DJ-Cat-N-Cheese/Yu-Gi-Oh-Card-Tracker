// All style sheets share one page, so the classes of an area start with its name: .decks-list in src/areas/decks.
import { globSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import { expect, test } from "vitest";

const web = resolve(import.meta.dirname, "..");

/** Selectors whose first class is not the area's. */
export function strangers(area, css) {
  return css
    .replaceAll(/\/\*[\s\S]*?\*\//g, "")
    .replaceAll(/@keyframes\s+[\w-]+\s*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}/g, "")
    .replaceAll(/@[^{;]+[{;]/g, "}")
    .split(/[{}]/)
    .filter((part, index, parts) => part.trim() && !part.includes(";") && parts[index + 1] !== undefined && !/^\s*[\w-]+\s*:[^.]*$/.test(part))
    .flatMap((selectors) => selectors.split(/,(?![^(]*\))/))
    .map((selector) => selector.trim())
    .filter((selector) => selector && !new RegExp(`^[a-z]*\\.${area}(-|\\b)`).test(selector));
}

test("the check finds foreign classes", () => {
  const css = ".decks-list, .decks-row:hover { color: red; }\n@media (min-width: 9px) { .decks { x: y; } .row { top: 0 } }\nbutton { a: b; }\n.decks-a, .cards-b { a: b }";
  expect(strangers("decks", css)).toEqual([".row", "button", ".cards-b"]);
});

test("every area styles only its own classes", () => {
  const found = globSync("src/areas/*/**/*.css", { cwd: web })
    .flatMap((file) => strangers(file.split(/[\\/]/)[2], readFileSync(resolve(web, file), "utf8")).map((selector) => `${file}: ${selector}`));
  expect(found).toEqual([]);
});
