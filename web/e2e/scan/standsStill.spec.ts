import { expect } from "@playwright/test";

import { ownPreferences } from "../app/helpers";
import { whatMoves } from "../app/standsStill";
import { noSealed, opened, product } from "../sealed/helpers";
import { emptySession, scanned, test } from "./session";

const late = (kind: string) => /^\/(openings|collections|scan\/printings|review\/.*|app\/manifest)$|\/compact$/.test(kind);
test("what comes late moves no button of the scan page, its list or Review", async ({ page }) => {
  test.setTimeout(240_000);
  await emptySession(page, "Steady", ["Blue"]);
  await noSealed(page);
  await opened(page, "Steady Box");
  await product(page, "Another Box");
  await scanned(page, { number: 4, shows: "rarityUnclear" }, { number: 8, shows: "editionUnclear" }, { number: 28 }, { number: 44 });
  for (const address of ["/scan", "/scan/session", "/review"]) {
    const { found, seen } = await whatMoves(page, address, undefined, late);
    expect(seen, address).toBeGreaterThan(5);
    expect.soft(found, address).toEqual([]);
  }
  await ownPreferences(page, { choices: { "scan.look": "list" } });
  const { found } = await whatMoves(page, "/scan/session", undefined, (kind) => kind.includes("prices") || kind.endsWith("/preferences"));
  expect.soft(found, "the list, chosen last, with its prices").toEqual([]);
  await noSealed(page);
});
