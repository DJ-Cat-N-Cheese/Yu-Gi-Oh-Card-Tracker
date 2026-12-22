// Playwright does not mute WebKit. A browser test that takes `test` past e2e/quiet.ts could be heard.
import { globSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import { expect, test } from "vitest";

const e2e = resolve(import.meta.dirname, "../e2e");
const takesTest = (code) => [...code.matchAll(/import\s+(?!type\b)\{([^}]*)\}\s+from\s+"@playwright\/test"/g)].some(([, names]) => /(^|[\s,])test\b/.test(names));

test("the check finds a test that could be heard", () => {
  expect(takesTest('import { expect, type Page, test } from "@playwright/test";')).toBe(true);
  expect(takesTest('import { expect, type Page } from "@playwright/test";\nimport { test } from "../quiet";')).toBe(false);
});

test("every browser test takes `test` from quiet.ts", () => {
  const files = globSync("**/*.ts", { cwd: e2e }).filter((file) => file !== "quiet.ts");
  expect(files.length).toBeGreaterThan(10);
  expect(files.filter((file) => takesTest(readFileSync(resolve(e2e, file), "utf8")))).toEqual([]);
});
