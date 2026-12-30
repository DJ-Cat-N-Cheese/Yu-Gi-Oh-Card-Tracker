import { expect } from "@playwright/test";

import { change, openSignedIn, signIn } from "../app/helpers";
import { test } from "../quiet";

test("a set renamed long ago is taken back under Changed", async ({ page }, info) => {
  await signIn(page);
  const code = `Z${info.project.name.replace(/\W/g, "").toUpperCase()}${info.repeatEachIndex}`;
  const made = await page.request.post("/api/v1/db/cards", { data: { name: `Old Change ${code}`, type: "Spell Card", desc: "Text" }, headers: { "X-OpenYuGi-Client": "web" } });
  expect(made.status(), await made.text()).toBe(201);
  const { id } = (await made.json()) as { id: number };
  await change(page, "POST", `/db/cards/${id}/variants`, { set_code: `${code}-EN001`, set_name: `Invented ${code}`, set_rarity: "Common" });
  await change(page, "POST", `/db/sets/${code}/rename`, { new_prefix: `Y${code}` });
  for (let number = 0; number < 51; number++) await change(page, "PATCH", `/db/cards/${id}`, { desc: `Text ${number}` });

  await openSignedIn(page, "/catalog?view=changed");
  const undo = page.getByRole("button", { name: new RegExp(`^Undo ?, ${code}: Now Y${code}$`) });
  await undo.scrollIntoViewIfNeeded();
  await expect(undo).toBeInViewport();
  await page.screenshot({ path: info.outputPath("changed.png") });
  await undo.click();
  await expect(page.locator(".toast", { hasText: `${code} taken back` })).toBeVisible();
  await expect(undo).toHaveCount(0);
  const card = (await (await page.request.get(`/api/v1/db/cards/${id}/entry`)).json()) as { card: { desc: string; card_sets: { set_code: string }[] } };
  expect(card.card.card_sets.map(({ set_code }) => set_code)).toEqual([`${code}-EN001`]);
  expect(card.card.desc).toBe("Text 50");
});

test("a deleted own card is brought back under Changed", async ({ page }, info) => {
  await signIn(page);
  const name = `Deleted Own ${info.project.name} ${info.repeatEachIndex}`;
  const made = await page.request.post("/api/v1/db/cards", { data: { name, type: "Spell Card", desc: "Text" }, headers: { "X-OpenYuGi-Client": "web" } });
  expect(made.status(), await made.text()).toBe(201);
  const { id } = (await made.json()) as { id: number };
  await change(page, "DELETE", `/db/cards/${id}`, undefined);

  await openSignedIn(page, "/catalog?view=changed");
  const undo = page.getByRole("button", { name: new RegExp(`^Undo ?, ${name}: Deleted$`) });
  await undo.scrollIntoViewIfNeeded();
  await expect(undo).toBeInViewport();
  await page.screenshot({ path: info.outputPath("deleted.png") });
  await undo.click();
  await expect(page.locator(".toast", { hasText: `${name} taken back` })).toBeVisible();
  await expect(undo).toHaveCount(0);
  expect((await page.request.get(`/api/v1/db/cards/${id}`)).status()).toBe(200);
});

test("an own printing that is removed again is not said to be back", async ({ page }, info) => {
  await signIn(page);
  const code = `R${info.project.name.replace(/\W/g, "").toUpperCase()}${info.repeatEachIndex}-EN001`;
  await change(page, "POST", "/db/cards/1031/variants", { set_code: code, set_name: "Invented", set_rarity: "Common" });
  await openSignedIn(page, "/catalog?card=1031");
  await page.getByText("My changes", { exact: true }).click();
  await page.getByRole("listitem").filter({ hasText: code }).getByRole("button", { name: /^Remove/ }).click();
  await expect(page.locator(".toast", { hasText: "Printing removed" })).toBeVisible();
});
