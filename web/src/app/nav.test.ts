import { expect, test } from "vitest";

import { AREAS, PLACES_UNDER_MORE, whereIs } from "./nav";

test.each([
  ["/", "Home", "Home"],
  ["/cards", "Cards", "Collection"],
  ["/cards/89631139", "Cards", "Collection"],
  ["/storage/Blue", "Cards", "Storage"],
  ["/money", "Money", "Profit and loss"],
  ["/money/purchases/42", "Money", "Purchases"],
  ["/scan/lab", "Add", "Scan"],
])("%s belongs to %s, %s", (path, area, page) => {
  const here = whereIs(path);
  expect([here.area?.label, here.page?.label]).toEqual([area, page]);
});

test("an address outside the menu belongs nowhere", () => {
  expect(whereIs("/cardsharp").area).toBeUndefined();
  expect(whereIs("/more").area).toBeUndefined();
});

test("a phone reaches every place through the bottom bar or More", () => {
  const all = AREAS.flatMap((area) => (area.pages.length > 0 ? area.pages : [area])).map((place) => place.to);
  const reachable = ["/", "/cards", "/scan", "/decks", ...PLACES_UNDER_MORE.map((place) => place.to)];
  expect(new Set(reachable)).toEqual(new Set(all));
});
