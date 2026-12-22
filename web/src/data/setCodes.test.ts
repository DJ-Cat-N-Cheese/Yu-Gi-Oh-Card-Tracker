import { expect, test } from "vitest";

import cases from "./setCodes.cases.json"; // the server's own answers, see tests/test_app_data_api.py
import { anySetCodeIn, asksLanguage, knownCodes, printedCode, splitSetCode, withoutRegion } from "./setCodes";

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
