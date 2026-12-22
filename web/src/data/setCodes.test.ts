import { expect, test } from "vitest";

import cases from "./setCodes.cases.json"; // the server's own answers, see tests/test_app_data_api.py
import { splitSetCode, withoutRegion } from "./setCodes";

test.each(Object.entries(cases.stripped))("%s without its region is %s", (code, stripped) => {
  expect(withoutRegion(code, cases.regions)).toBe(stripped);
});

test("a set code has three parts", () => {
  expect(splitSetCode("LOB-DE001", cases.regions)).toEqual(["LOB", "DE", "001"]);
  expect(splitSetCode("SDY-006", cases.regions)).toEqual(["SDY", "", "006"]);
  expect(splitSetCode("LOB", cases.regions)).toEqual(["LOB", "", ""]);
});
