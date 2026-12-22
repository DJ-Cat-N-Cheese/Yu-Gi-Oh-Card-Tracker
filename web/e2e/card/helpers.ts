import { expect, type Page } from "@playwright/test";

const WEB = { "X-OpenYuGi-Client": "web" };

/** The card of these tests: three printings, the first is owned in English and German. */
export const CARD = 1014;

export interface TestPrinting {
  set_code: string;
  rarity: string;
}

/** The printings of a card as the server has them. */
export async function printingsOf(page: Page, card: number): Promise<TestPrinting[]> {
  const answer = await page.request.get(`/api/v1/db/cards/${card}`);
  expect(answer.ok()).toBe(true);
  const { card_sets: sets } = (await answer.json()) as { card_sets: { set_code: string; set_rarity: string }[] };
  return sets.map((one) => ({ set_code: one.set_code, rarity: one.set_rarity }));
}

export interface TestScan extends TestPrinting {
  card_id: number;
  /** Every colour is another picture. */
  colour: string;
  language?: string;
  captured_at?: string;
  quality?: string;
  quality_reason?: string;
}

/** An own scan of exactly this printing. A page has to be open already: it draws the picture, so no file is kept. */
export async function addScan(page: Page, { card_id: card, colour, set_code, rarity, language = "EN", ...more }: TestScan): Promise<string> {
  const fields = {
    card_id: `${card}`,
    printing: JSON.stringify({ set_code, rarity, language, first_edition: false }),
    captured_at: more.captured_at ?? new Date().toISOString(),
    quality: more.quality ?? "ok",
    ...(more.quality_reason && { quality_reason: more.quality_reason }),
  };
  const answer = await page.evaluate(async ([fill, values, headers]) => {
    const canvas = document.createElement("canvas");
    canvas.width = 421;
    canvas.height = 614;
    const pen = canvas.getContext("2d")!;
    pen.fillStyle = fill;
    pen.fillRect(0, 0, 421, 614);
    pen.fillStyle = "#222";
    pen.fillRect(40, 100, 341, 330);
    const form = new FormData();
    form.append("picture", await new Promise<Blob>((done) => canvas.toBlob((blob) => done(blob!))), "scan.png");
    for (const [name, value] of Object.entries(values)) form.append(name, value);
    const sent = await fetch("/api/v1/card-scans", { method: "POST", body: form, headers });
    return { ok: sent.ok, text: await sent.text() };
  }, [colour, fields, WEB] as const);
  expect(answer.ok, answer.text).toBe(true);
  return (JSON.parse(answer.text) as { scan_id: string }).scan_id;
}
