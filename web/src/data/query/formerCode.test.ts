import { expect, test } from "vitest";

import { testLibrary } from "../testLibrary";
import { searchText } from "./search";

test("a corrected code finds the copy, and the stored one still does", () => {
  const library = testLibrary([{ id: 1, name: "Test Dragon", printings: [{ code: "ALP-EN011", rarity: "Rare" }] }], [{ id: 1, code: "ALP-EN011", rarity: "Rare" }]);
  const stored = { ...library, stacks: { ...library.stacks, formerCode: ["ALP-EN001"] } };
  for (const code of ["ALP-EN011", "ALP-EN001"]) expect(searchText(stored, code)!.printings![0]).toBe(1);
  expect(searchText(library, "ALP-EN001")!.printings?.[0] ?? 0).toBe(0);
});
