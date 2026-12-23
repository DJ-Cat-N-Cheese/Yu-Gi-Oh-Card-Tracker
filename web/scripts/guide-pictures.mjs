// The pictures of the guides in docs/images, with invented cards. After `npx vite build --mode e2e`:
//   PYTHON=../.venv/bin/python node scripts/guide-pictures.mjs [name …]
// It starts its own server (WEB_TEST_PORT, 8110) with drawn card pictures and stops it again. PICTURES names another folder.
import { spawn } from "node:child_process";
import { chromium, devices } from "@playwright/test";

const ADDRESS = `http://127.0.0.1:${process.env.WEB_TEST_PORT ?? "8110"}`;
const FOLDER = process.env.PICTURES ?? "../docs/images";
const WEB = { "X-OpenYuGi-Client": "web" };
const only = process.argv.slice(2);

const TABLE = `Name,Set Code,Rarity,Quantity,Condition,Language,Price
Crimson Dragon 3,DS13-EN003,Ultra Rare,2,Near Mint,English,1.20
Emerald Dragon 5,DS15-EN005,Starlight Rare,1,Good,English,"1.500"
Ashen Dragon 8,DS18-EN008,Super Rare,1,Near Mint,German,3.40
`;

/** name, address, what to do before the picture; phone: also a picture at 390 px, or "only" that one. */
const PICTURES = [
  { name: "home", at: "/", phone: true },
  { name: "cards", at: "/cards", phone: true },
  { name: "filters", at: "/cards", act: (page) => page.getByRole("button", { name: "More filters" }).first().click() },
  { name: "card", at: "/cards/1002", phone: true },
  { name: "storage", at: "/storage" },
  { name: "binder", at: "/storage/Blue%20Binder" },
  { name: "sets", at: "/sets" },
  { name: "set", at: "/sets", act: (page) => page.locator("main a[href^='/sets/']").first().click() },
  { name: "add", at: "/add" },
  { name: "import", at: "/import", act: upload },
  { name: "decks", at: "/decks" },
  { name: "deck", at: "/decks/Tournaments/Azure%20Lanterns" },
  { name: "playtest", at: "/playtest?deck=Tournaments%2FAzure%20Lanterns.ydk&against=Tournaments%2FNight%20Watch.ydk" },
  { name: "scan", at: "/scan", phone: "only" },
  { name: "catalog", at: "/catalog" },
  { name: "updates", at: "/updates" },
  { name: "history", at: "/history" },
];

async function upload(page) {
  await page.locator('input[type="file"]').setInputFiles({ name: "cards.csv", mimeType: "text/csv", buffer: Buffer.from(TABLE) });
  await page.waitForURL(/\/import\/imp-/);
}

const add = (card, code, rarity) => ({ op: "add", card_id: card, set_code: code, rarity, quantity: 1, storage_location: "Trade Box" });
/** 40 cards: 20 different ones, twice each. */
const main = (from) => Array.from({ length: 40 }, (_, at) => 1000 + from + Math.floor(at / 2));

async function prepare(request) {
  const send = async (method, path, data) => {
    const answer = await request.fetch(`${ADDRESS}/api/v1${path}`, { method, data, headers: WEB });
    if (!answer.ok()) throw new Error(`${method} ${path}: ${await answer.text()}`);
    return answer.json();
  };
  await send("POST", "/session", { username: "admin", password: "fictional-password" });
  const binder = "/collections/Demo.json/storage";
  await send("PATCH", `${binder}/Blue%20Binder`, { layout_type: "binder", pages: 6, rows: 3, cols: 3 });
  await send("POST", binder, { name: "Trade Box", type: "Box" });
  await send("POST", "/collections/Demo.json/batch", { operations: [add(1003, "DS13-EN003", "Ultra Rare"), add(1005, "DS15-EN005", "Starlight Rare"), add(1008, "DS18-EN008", "Super Rare"), add(1002, "DS12-EN002", "Super Rare")] });
  const slots = Array.from({ length: 18 }, (_, at) => 1040 + at).map((card, at) => ({ card, slot: `P${Math.floor(at / 9) + 1}-S${(at % 9) + 1}` }));
  const operations = [];
  for (const { card, slot } of slots) {
    const { card_sets: sets } = await (await request.get(`${ADDRESS}/api/v1/db/cards/${card}`)).json();
    operations.push({ ...add(card, sets[0].set_code, sets[0].set_rarity), storage_location: "Blue Binder", storage_position: slot });
  }
  await send("POST", "/collections/Demo.json/batch", { operations });
  await send("POST", "/deck-folders", { path: "Tournaments", color: "#5e86dc", description: "For the store" });
  await send("POST", "/decks", { name: "Azure Lanterns", folder: "Tournaments", main: main(2), extra: [], side: [1030, 1031] });
  await send("POST", "/decks", { name: "Night Watch", folder: "Tournaments", main: main(24), extra: [], side: [] });
}

if (await fetch(ADDRESS).then(() => true, () => false)) throw new Error(`Another server runs at ${ADDRESS}. Choose a free WEB_TEST_PORT.`);
const unknown = only.filter((name) => !PICTURES.some((one) => one.name === name));
if (unknown.length > 0) throw new Error(`No such picture: ${unknown.join(", ")}`);
const server = spawn(process.env.PYTHON ?? "python3", ["e2e/server.py"], { env: { ...process.env, DEMO_ART: "1", DEMO_CARDS: "120" }, stdio: ["ignore", "ignore", "inherit"] });
const browser = await chromium.launch({ args: ["--mute-audio"] });
try {
  for (let tries = 0; !(await fetch(`${ADDRESS}/api/v1/session`).catch(() => undefined))?.ok; tries++) {
    if (tries > 240 || server.exitCode !== null) throw new Error("The server did not start");
    await new Promise((resolve) => setTimeout(resolve, 250));
  }
  const wide = await browser.newContext({ ...devices["Desktop Chrome"], viewport: { width: 1440, height: 900 }, baseURL: ADDRESS, reducedMotion: "reduce" });
  await prepare(wide.request);
  const phone = await browser.newContext({ ...devices["Desktop Chrome"], viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true, baseURL: ADDRESS, reducedMotion: "reduce", storageState: await wide.storageState() });
  for (const { name, at, act, phone: small } of PICTURES) {
    if (only.length > 0 && !only.includes(name)) continue;
    for (const [context, ending] of small ? [[wide, ""], [phone, "-phone"]].slice(small === "only" ? 1 : 0) : [[wide, ""]]) {
      const page = await context.newPage();
      await page.goto(at);
      await page.locator("h1").first().waitFor({ state: "attached" });
      await act?.(page);
      await page.waitForLoadState("networkidle").catch(() => undefined);
      await page.waitForTimeout(1200);
      await page.screenshot({ path: `${FOLDER}/${name}${ending}.jpg`, type: "jpeg", quality: 72 });
      await page.close();
    }
  }
} finally {
  await browser.close();
  server.kill("SIGTERM");
}
