import { expect, test } from "vitest";

import { amountIn, dateIn, type Reading } from "./reading";
import cases from "./setCodes.cases.json";
import { knownCodes, setCodeIn } from "./setCodes";

const valueOf = <Value>(reading: Reading<Value>) => (reading.is === "read" ? reading.value : null);
const readAmount = (text: string, currency?: string) => valueOf(amountIn(text, currency));
const readDate = (...input: Parameters<typeof dateIn>) => valueOf(dateIn(...input));
const buttons = (reading: { is: string; choices?: { label: string }[] }) => (reading.is === "ask" ? reading.choices!.map(({ label }) => label) : reading.is);

test.each([
  ["12,50", 1250], ["12.50", 1250], ["€ 12.50", 1250], ["12,5", 1250], ["12", 1200], ["12.50 €", 1250], ["0", 0], ["0,05", 5],
  ["1.234,56", 123456], ["1,234.56", 123456], ["1 234,56", 123456], ["1.234", 123400], ["1,234", 123400], ["12.505", 1250500],
  ["1.234.567", 123456700], ["1234.5", 123450], ["1.000,00", 100000],
  ["1'234.50", 123450], ["1 234 567", 123456700], ["12.50 EUR", 1250], ["EUR 12", 1200], ["12 euro", 1200], ["12,-", 1200], ["12,--", 1200], [",50", 50], ["12€", 1200], ["1 000", 100000],
])("%s is certain", (text, cents) => expect(readAmount(text)).toBe(cents));

test.each(["abc", "1.2345", "-5", "1,2,3", "0.123", "12.345.6789", "$12", "12 USD", "12.50 3", "12,50€ 3", "1 23 4", "12-50", "1.234 5"])("%s is wrong", (text) => {
  expect(amountIn(text).is).toBe("wrong");
  expect(readAmount(text)).toBeNull();
});
test.each(["12,", "€", "1.234,", "1.234.5", "12 5", "12€5", "12 EU", "1 234 5", "€12 €3", ","])("%s is not finished", (text) => expect(amountIn(text).is).toBe("open"));

test("one sign and three zeros are asked, and each answer is certain", () => {
  expect(buttons(amountIn("1.000"))).toEqual(["€1.00", "€1,000.00"]);
  expect(buttons(amountIn("12,000"))).toEqual(["€12.00", "€12,000.00"]);
  expect(readAmount("1.000")).toBeNull();
  const asked = amountIn("1.000");
  expect(asked.is === "ask" && asked.choices.map(({ text }) => readAmount(text))).toEqual([100, 100000]);
});

test("a currency or a space inside the number is only a question", () => {
  expect(buttons(amountIn("12€50"))).toEqual(["€12.50"]);
  expect(buttons(amountIn("3 € 50"))).toEqual(["€3.50"]);
  expect(buttons(amountIn("12 50"))).toEqual(["€12.50", "€1,250.00"]);
  expect(buttons(amountIn("5'50"))).toEqual(["€5.50", "€550.00"]);
});

test("another currency is read as itself only", () => {
  expect([readAmount("$12", "$"), readAmount("12.50 USD", "$"), readAmount("€12", "$")]).toEqual([1200, 1250, null]);
});

const now = "2026-12-22";
test.each([
  ["2026-12-22", "2026-12-22"], ["22.12.2026", "2026-12-22"], ["22.12.26", "2026-12-22"], ["22 Dec 2026", "2026-12-22"],
  ["22.12.", "2026-12-22"], ["23.12.", "2025-12-23"], ["1.2.", "2026-02-01"], ["29.2.", "2024-02-29"], ["Dec 3, 2026", "2026-12-03"],
  ["22/12/2026", "2026-12-22"], ["12/22/2026", "2026-12-22"], ["5/5/2026", "2026-05-05"], ["22. 12. 2026", "2026-12-22"],
  ["22.12", "2026-12-22"], ["23.12", "2025-12-23"], ["22-12-2026", "2026-12-22"], ["5 Mai 2026", "2026-05-05"], ["3. Okt. 2025", "2025-10-03"], ["1 März 2026", "2026-03-01"],
  ["24 Dez 2025", "2025-12-24"], ["1 Sept 2026", "2026-09-01"], ["22.1", "2026-01-22"],
])("%s is the day %s", (text, day) => expect(readDate(text, { now })).toBe(day));

test.each(["2", "22.", "22-1", "5 Mä", "Dez", "22.12.2", "2026-", "22 De", "3/4"])("%s can still become a day", (text) => expect(dateIn(text, { now }).is).toBe("open"));
test.each(["99.", "abc", "31.2.2026", "22.13.", "2026-02-30", "22 marble 2026", "22.13"])("%s is no day", (text) => expect(dateIn(text, { now }).is).toBe("wrong"));

test("a day that both ways of writing allow is asked", () => {
  expect(buttons(dateIn("03/04/2026", { now }))).toEqual(["3 April 2026", "4 March 2026"]);
  // One of the two has not come yet, so it cannot be the day of a purchase.
  expect(readDate("01/12/2026", { now: "2026-06-01", past: true })).toBe("2026-01-12");
});

test("a day that has not come is refused for purchases only", () => {
  expect(dateIn("23.12.2026", { now, past: true })).toEqual({ is: "wrong", why: "This day has not come yet" });
  expect(readDate("23.12.2026", { now })).toBe("2026-12-23");
});

const codes = knownCodes(["LOB-EN001", "LOB-DE001", "LOB-EN002", "SDY-006", "DS10-EN001", ""], cases.regions);
test.each([["lob en001", "LOB-EN001"], ["LOBEN001", "LOB-EN001"], ["lob–en001", "LOB-EN001"], ["LOB.EN001", "LOB-EN001"], ["sdy 006", "SDY-006"]])("%s is %s", (text, code) => {
  expect(setCodeIn(text, codes)).toMatchObject({ is: "read", value: code });
});
test("a code is never guessed", () => {
  expect(buttons(setCodeIn("lob 001", codes))).toEqual(["LOB-DE001", "LOB-EN001"]);
  expect(buttons(setCodeIn("lob 002", codes))).toEqual(["LOB-EN002"]);
  expect(setCodeIn("L0B-EN001", codes)).toMatchObject({ is: "ask", question: "Did you mean" });
  expect(setCodeIn("lob-en", codes).is).toBe("open");
  expect(setCodeIn("SDY-999", codes)).toMatchObject({ why: "No printing SDY-999. SDY has 1 printing" });
  const many = knownCodes(Array.from({ length: 9 }, (_, set) => `A${set}-EN001`).flatMap((code) => [code, code.replace("-", "")]).concat(["B-EN001", "B-DE001", "B-FR001", "B-IT001", "B-PT001", "B-SP001", "B-JP001", "B-KR001", "B-AE001"]), { ...cases.regions, AE: "AE" });
  expect(setCodeIn("b001", many)).toMatchObject({ question: "Which printing? These are 8 of 9; type more of the code" });
  expect(setCodeIn("LOB-EN999", codes)).toEqual({ is: "wrong", why: "No printing LOB-EN999. LOB has 3 printings" });
});

test("a currency of several letters is taken only as a whole", () => {
  expect(amountIn("CHF 12", "CHF")).toMatchObject({ value: 1200 });
  expect(amountIn("12.50 chf", "CHF")).toMatchObject({ value: 1250 });
  expect(amountIn("C12", "CHF").is).toBe("wrong");
  expect(amountIn("12€50")).toMatchObject({ is: "ask", question: "Did you mean" });
});

const strict = (text: string) => amountIn(text, "€", true);
test("strict: an amount of another program that can be read in two ways is asked", () => {
  expect(strict("1.500")).toMatchObject({ is: "ask", choices: [{ text: "1.50" }, { text: "1500.00" }] });
  expect(strict("1,505")).toMatchObject({ is: "ask", choices: [{ text: "1505.00" }] });
  expect(strict("1.234,56")).toMatchObject({ is: "read", value: 123456 });
  expect(strict("1.234.500")).toMatchObject({ is: "read", value: 123450000 });
  expect(strict("12,50")).toMatchObject({ is: "read", value: 1250 });
});
