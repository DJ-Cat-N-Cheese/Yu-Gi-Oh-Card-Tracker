import { expect, test } from "vitest";

import { amountIn, dateIn, readAmount, readDate } from "./reading";
import cases from "./setCodes.cases.json";
import { knownCodes, setCodeIn } from "./setCodes";

const buttons = (reading: { is: string; choices?: { label: string }[] }) => (reading.is === "ask" ? reading.choices!.map(({ label }) => label) : reading.is);

test.each([
  ["12,50", 1250], ["12.50", 1250], ["€ 12.50", 1250], ["12,5", 1250], ["12", 1200], ["12.50 €", 1250], ["0", 0], ["0,05", 5],
  ["1.234,56", 123456], ["1,234.56", 123456], ["1 234,56", 123456], ["1.234", 123400], ["1,234", 123400], ["12.505", 1250500],
  ["1.234.567", 123456700], ["1234.5", 123450], ["1.000,00", 100000],
])("%s is certain", (text, cents) => expect(readAmount(text)).toBe(cents));

test.each(["abc", "1.2345", "-5", "1,2,3", "0.123", "12.345.6789", "$12", "12 USD"])("%s is wrong", (text) => {
  expect(amountIn(text).is).toBe("wrong");
  expect(readAmount(text)).toBeNull();
});
test.each(["12,", "€", "1.234,", "1.234.5"])("%s is not finished", (text) => expect(amountIn(text).is).toBe("open"));

test("one sign and three zeros are asked, and each answer is certain", () => {
  expect(buttons(amountIn("1.000"))).toEqual(["€1.00", "€1,000.00"]);
  expect(buttons(amountIn("12,000"))).toEqual(["€12.00", "€12,000.00"]);
  expect(readAmount("1.000")).toBeNull();
  const asked = amountIn("1.000");
  expect(asked.is === "ask" && asked.choices.map(({ text }) => readAmount(text))).toEqual([100, 100000]);
});

const now = "2026-12-22";
test.each([
  ["2026-12-22", "2026-12-22"], ["22.12.2026", "2026-12-22"], ["22.12.26", "2026-12-22"], ["22 Dec 2026", "2026-12-22"],
  ["22.12.", "2026-12-22"], ["23.12.", "2025-12-23"], ["1.2.", "2026-02-01"], ["29.2.", "2024-02-29"], ["Dec 3, 2026", "2026-12-03"],
  ["22/12/2026", "2026-12-22"], ["12/22/2026", "2026-12-22"], ["5/5/2026", "2026-05-05"], ["22. 12. 2026", "2026-12-22"],
])("%s is the day %s", (text, day) => expect(readDate(text, { now })).toBe(day));

test.each(["2", "22.", "22.1", "22.12.2", "2026-", "22 De", "3/4"])("%s can still become a day", (text) => expect(dateIn(text, { now }).is).toBe("open"));
test.each(["99.", "abc", "31.2.2026", "22.13.", "2026-02-30"])("%s is no day", (text) => expect(dateIn(text, { now }).is).toBe("wrong"));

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
  expect(setCodeIn("LOB-EN999", codes)).toEqual({ is: "wrong", why: "No printing LOB-EN999. LOB has 3 printings" });
});
