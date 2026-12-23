import { expect, test } from "vitest";

import { entryOf } from "../../data/library";
import { testLibrary } from "../../data/testLibrary";
import { formOf, operationOf } from "./editCopy";

test("a German copy stays as it is when its printing is corrected", () => {
  const library = testLibrary(
    [{ id: 1, name: "A", printings: [{ code: "AAA-EN001", rarity: "Rare" }, { code: "BBB-EN002", rarity: "Common" }] }],
    [{ id: 1, code: "AAA-DE001", rarity: "Rare", language: "DE", condition: "Played", first: true, storage: "Blue Binder" }],
  );
  const form = { ...formOf(library, 0), printing: library.printings.code.indexOf("BBB-EN002") };
  const { changes, printing } = operationOf(library, 0, form, entryOf(library, 0)) as { changes: unknown; printing: unknown };
  expect(changes).toEqual({ language: "DE", condition: "Played", first_edition: true, storage_location: "Blue Binder", storage_position: null });
  expect(printing).toMatchObject({ set_code: "BBB-DE002", rarity: "Common", not_in_catalog: false });
  const typed = operationOf(library, 0, { ...form, typed: { code: "CCC-DE003", rarity: "Rare" } }, entryOf(library, 0));
  expect(typed).toMatchObject({ printing: { set_code: "CCC-DE003", not_in_catalog: true } }); // "Not in this list"
});
