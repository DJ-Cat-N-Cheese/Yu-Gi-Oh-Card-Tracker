import { test } from "@playwright/test";

import { openSignedIn, ownCollection, ownPreferences } from "../app/helpers";
import { addScan, CARD, printingsOf } from "./helpers";

test("look", async ({ page }, info) => {
  await openSignedIn(page, "/");
  const [first, second] = await printingsOf(page, CARD);
  const german = { ...first!, set_code: first!.set_code.replace("-EN", "-DE") };
  await ownCollection(page, "Look", [
    { card_id: CARD, ...first!, language: "EN", storage_location: "Blue Binder", quantity: 2 },
    { card_id: CARD, ...german, language: "DE", condition: "Played" },
    { card_id: CARD, ...second!, first_edition: true },
  ], ["Blue Binder"]);
  await addScan(page, { card_id: CARD, ...first!, colour: "#a33" });
  await addScan(page, { card_id: CARD, ...german, colour: "#3a3", language: "DE", quality: "poor", quality_reason: "blurry" });
  await addScan(page, { card_id: CARD, ...second!, colour: "#33a", captured_at: "2026-12-18T08:00:00Z" });
  const shot = (name: string) => page.screenshot({ path: `../../overhaul/reviews/logs-g1/shots/${name}-${info.project.name}.png`, fullPage: true });
  await page.goto(`/cards/${CARD}`);
  await page.waitForTimeout(2500);
  await shot("card");
  await page.goto(`/cards/${CARD}?${new URLSearchParams({ code: first!.set_code, rarity: first!.rarity })}`);
  await page.waitForTimeout(2000);
  await shot("printing");
  await page.goto("/cards");
  await page.waitForTimeout(1500);
  await shot("own");
  await page.getByRole("button", { name: "What is shown" }).click();
  await page.getByRole("menuitemcheckbox", { name: /My scans/ }).or(page.getByRole("menuitemradio", { name: /My scans/ })).or(page.getByRole("menuitem", { name: /My scans/ })).click();
  await page.waitForTimeout(800);
  await shot("own-scans");
  await ownPreferences(page, { collection: "Demo.json" });
  await page.goto("/cards");
  await page.waitForTimeout(1500);
  await shot("collection");
  await page.getByRole("button", { name: "What this consists of" }).click();
  await page.waitForTimeout(700);
  await page.screenshot({ path: `../../overhaul/reviews/logs-g1/shots/breakdown-${info.project.name}.png` });
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: "More filters" }).click();
  await page.waitForTimeout(700);
  await page.screenshot({ path: `../../overhaul/reviews/logs-g1/shots/filters-${info.project.name}.png` });
  await page.keyboard.press("Escape");
  await ownPreferences(page, { collection: "Demo.json", cards: { look: "list" } });
  await page.goto("/cards");
  await page.waitForTimeout(1500);
  await page.screenshot({ path: `../../overhaul/reviews/logs-g1/shots/list-${info.project.name}.png` });
  await page.getByRole("button", { name: "More", exact: true }).last().click();
  await page.getByText("Select several").click();
  await page.getByRole("checkbox").nth(0).check();
  await page.getByRole("checkbox").nth(1).check();
  await page.getByRole("button", { name: "Move", exact: true }).click();
  await page.waitForTimeout(700);
  await page.screenshot({ path: `../../overhaul/reviews/logs-g1/shots/move-${info.project.name}.png` });
});
