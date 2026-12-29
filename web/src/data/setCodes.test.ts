import { expect, test } from "vitest";

import cases from "./setCodes.cases.json"; // the server's own answers, see tests/test_app_data_api.py
import { anySetCodeIn, asksLanguage, codeOnCard, isCardNumber, knownCodes, letteredCode, onCard, printedCode, splitSetCode, withoutRegion } from "./setCodes";

test.each(Object.entries(cases.stripped))("%s without its region is %s", (code, stripped) => {
  expect(withoutRegion(code, cases.regions)).toBe(stripped);
});

test("a set code has three parts", () => {
  expect(splitSetCode("LOB-DE001", cases.regions)).toEqual(["LOB", "DE", "001"]);
  expect(splitSetCode("SDY-006", cases.regions)).toEqual(["SDY", "", "006"]);
  expect(splitSetCode("LOB", cases.regions)).toEqual(["LOB", "", ""]);
});

test("a code the catalog lacks is written as on a card, or not accepted; the same on the server", () => {
  const written = { "ds99 en007": "DS99-EN007", DS99EN007: "DS99-EN007", "ds99–en007": "DS99-EN007", "ds99 en 007": "DS99-EN007", dds001: "DDS-001", lobe001: undefined, ds99: undefined, "007": undefined, "some words": undefined };
  for (const [typed, code] of Object.entries(written)) expect(printedCode(typed)).toBe(code);
  const none = knownCodes(["LOB-EN001", "LOB-DE001"], { EN: "EN", DE: "DE" });
  expect(anySetCodeIn("ds99 en007", none)).toMatchObject({ is: "read", value: "DS99-EN007" });
  expect(anySetCodeIn("loben001", none)).toMatchObject({ is: "read", value: "LOB-EN001" });
  expect(anySetCodeIn("lob001", none).is).toBe("ask"); // the catalog has it in two languages
  expect(anySetCodeIn("LOB-001", none)).toMatchObject({ is: "read", value: "LOB-001" });
  expect(anySetCodeIn("lob", none).is).toBe("wrong");
});

const one = (id: string, set_code: string, more = {}) => ({ id, set_code, rarity: "Common", image_id: 1, ...more });
test("a printing of the catalog is shown as it is on a card of this language, and once", () => {
  const regions = { E: "EN", G: "DE", EN: "EN", AE: "EN", DE: "DE", FR: "FR", TC: "ZH" };
  const as = { "LOB-EN001": "LOB-DE001", "LOB-E001": "LOB-G001", "LOB-DE001": "LOB-DE001", "SDK-001": "SDK-001" };
  for (const [code, german] of Object.entries(as)) expect(codeOnCard(code, "DE", regions)).toBe(german);
  expect(codeOnCard("LOB-AE001", "EN", regions)).toBe("LOB-AE001");
  expect(codeOnCard("LOB-DE001", null, regions)).toBe("LOB-DE001");
  const printings = [one("en", "LOB-EN001"), one("de", "LOB-DE001"), one("rare", "LOB-EN001", { rarity: "Rare" }), one("french", "LOB-FR001")];
  expect(onCard(printings, "DE", regions).map(({ id, code }) => [id, code])).toEqual([["de", "LOB-DE001"], ["rare", "LOB-DE001"]]);
  expect(onCard(printings, "EN", regions).map(({ id }) => id)).toEqual(["en", "rare"]);
  expect(onCard(printings, null, regions)).toHaveLength(4);
});

test("a code without letters means the printing of the card that the catalog lists with them", () => {
  const regions = { E: "EN", G: "DE", EN: "EN", DE: "DE", FR: "FR" };
  expect(letteredCode("DS11-012", ["DS11-DE012", "DS11-EN012", "DS11-EN013"], regions)).toBe("DS11-EN012");
  expect(letteredCode("DS11-012", ["DS11-FR012"], regions)).toBe("DS11-FR012");
  expect(letteredCode("DS11-012", ["DS11-A012", "DS11-E012", "DS11-EN012"], regions)).toBe("DS11-EN012");
  expect(letteredCode("DS11-012", ["DS11-A012", "DS11-E012"], regions)).toBe("DS11-E012");
  expect(letteredCode("OLD-012", ["OLD-012", "OLD-EN012"], regions)).toBe("OLD-012");
  expect(letteredCode("ZZ99-012", ["DS11-EN012"], regions)).toBe("ZZ99-012");
  expect(letteredCode("DS11-DE012", ["DS11-EN012"], regions)).toBe("DS11-DE012");
});

test("the letter O for a zero is asked, also in a code written in full; the same on the server", () => {
  const codes = knownCodes(["LOB-EN001", "DS23-EN061"], { EN: "EN", DE: "DE" });
  const meant = { "ds23-eno61": "DS23-EN061", "ds23 eno61": "DS23-EN061", "L0B-EN999": "LOB-EN999", "ZZ99-ENOO7": "ZZ99-EN007" };
  for (const [typed, code] of Object.entries(meant)) expect(anySetCodeIn(typed, codes)).toMatchObject({ is: "ask", choices: [{ text: code }] });
  expect(anySetCodeIn("DS23-EN099", codes)).toMatchObject({ is: "read", value: "DS23-EN099" });
});

test("a printing that is only English asks for the language of a copy in another one", () => {
  const german = { code: "LOB-DE001", language: "DE" };
  expect(asksLanguage("SDY-006", german, cases.regions)).toBe(true);
  expect(asksLanguage("SDY-EN006", german, cases.regions)).toBe(false); // a German one is SDY-DE006
  expect(asksLanguage("SDY-006", { code: "LOB-EN001", language: "EN" }, cases.regions)).toBe(false);
  expect(asksLanguage("SDY-006", { code: "LOB-001", language: "DE" }, cases.regions)).toBe(false); // the owner has said so before
});

test("the number of a card is what stands on cards, and nothing else", () => {
  for (const number of ["EN001", "001", "E001", "G006", "A001", "SE1", "ENSE1", "ENSP1", "ENTKN", "EN0??", "IN051", "DE002"]) expect(isCardNumber(number), number).toBe(true);
  for (const number of ["", "../X Y", "日本 🐉", "EN 001", "EN-001", "ABC", "12345", "EN001!"]) expect(isCardNumber(number), number).toBe(false);
});
