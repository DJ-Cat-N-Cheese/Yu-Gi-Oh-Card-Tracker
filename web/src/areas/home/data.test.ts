import { expect, test } from "vitest";

import { percent } from "./data";
import { linesOf } from "./Waiting";

test("a small part never becomes nothing", () => {
  expect(percent(0, 0)).toBe("0 %");
  expect(percent(1, 45_048)).toBe("under 0.1 %");
  expect(percent(268, 14_178)).toBe("1.9 %");
  expect(percent(5, 5)).toBe("100 %");
});

test("what waits says what to do; what is not known is not a line", () => {
  const nothing = { scans_to_check: null, openings: [], imports: [], failed_updates: [], money: null, failed: ["scans_to_check" as const] };
  expect(linesOf(nothing)).toEqual([]);
  const lines = linesOf({
    ...nothing,
    failed: [],
    scans_to_check: 1,
    openings: [{ id: "a", name: "Glorious Victors", pack: 10, packs_closed: 14 }, { id: "b", name: "", pack: null, packs_closed: null }],
    imports: [{ id: "c", filename: null, kind: "csv", rows: 1 }],
    failed_updates: ["Prices", "Cards"],
  });
  expect(lines.map(({ title, detail }) => [title, detail])).toEqual([
    ["Continue pack 10", "Glorious Victors, 14 packs still closed"], ["Continue opening", undefined], ["1 scan to check", undefined],
    ["Finish an import", "1 row"], ["2 updates failed", "Prices, Cards"],
  ]);
});
