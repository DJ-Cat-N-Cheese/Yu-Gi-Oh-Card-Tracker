import { expect, test } from "vitest";

import { changeOperations } from "../../data/changeCopies";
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

test("another language makes the same of a copy here as for many at once", () => {
  const library = testLibrary(
    [{ id: 1, name: "A", printings: [{ code: "AAA-EN001", rarity: "Rare" }, { code: "BBB-E002", rarity: "Common" }, { code: "CCC-003", rarity: "Common" }] }],
    [{ id: 1, code: "AAA-EN001", rarity: "Rare" }, { id: 1, code: "AAA-FR001", rarity: "Rare", language: "FR" }, { id: 1, code: "BBB-E002", rarity: "Common" }, { id: 1, code: "CCC-003", rarity: "Common" }, { id: 1, code: "ZZZ-EN009", rarity: "Common" }],
  );
  const stacks = [0, 1, 2, 3, 4];
  const many = changeOperations(library, stacks, { language: "DE" });
  const single = stacks.map((stack) => operationOf(library, stack, { ...formOf(library, stack), language: "DE" }, entryOf(library, stack)));
  const printings = (operations: typeof many) => operations.map((one) => (one.op === "edit" ? one.printing : null));
  expect(printings(many)).toEqual(printings(single));
  expect(printings(many).map((one) => one?.set_code)).toEqual(["AAA-DE001", "AAA-DE001", "BBB-G002", undefined, "ZZZ-DE009"]);
});
