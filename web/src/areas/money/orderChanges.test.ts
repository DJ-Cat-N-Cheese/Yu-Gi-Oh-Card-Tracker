import { expect, test } from "vitest";

import { NEW_ITEM } from "../../ui/OrderChange";
import type { EntryLine } from "./data";
import { changesOf, itemOf, lineChanges, lineOf, wantedWords } from "./orderChanges";

const item = (name: string, code: string, language = "EN") =>
  ({ kind: "card" as const, key: `1/${code}`, game: "yugioh", label: `${name} ${code}`, facets: { language, condition: "Near Mint", edition: "unlimited" }, info: { set_code: code, rarity: "Common" } });
const line = (more: Partial<EntryLine> = {}) =>
  ({ id: "2", item: item("Emerald Dragon 5", "DS15-EN005"), label: "", image_id: 5, quantity: 2, amount: "6.40", unit_amount: "3.20", never_came: 0, changes: [], gone: [], ...more }) as unknown as EntryLine;

test("only what is different is sent", () => {
  const now = itemOf(line());
  const change = { what: "change" as const, copies: 1, note: "" };
  expect(changesOf([{ line: "2", change: { ...change, item: { ...now, language: "DE" } } }], [line()])).toEqual([{ do: "change", line: "2", quantity: 1, to: { kind: "card", language: "DE" }, note: "" }]);
  expect(changesOf([{ line: "2", change: { ...change, each: 100 } }], [line()])[0]).toMatchObject({ do: "change", price: "1.00" });
  expect(changesOf([{ line: "2", change: { ...change, back: 50, day: "2026-12-01" } }], [line()])[0]).toEqual({ do: "refund", line: "2", amount: "0.50", date: "2026-12-01", note: "" });
});

test("something else is named exactly, with all that is said about it", () => {
  const other = { ...NEW_ITEM, printing: { card_id: 7, variant_id: "v7", name: "Silent Dragon 2", set_code: "DS12-EN002", rarity: "Common" } };
  expect(changesOf([{ line: "2", change: { what: "replace", copies: 2, item: other, note: "Sold out" } }], [line()])[0])
    .toEqual({ do: "replace", line: "2", quantity: 2, to: { kind: "card", item: "card:7/v7", language: "EN", condition: "Near Mint", first_edition: false }, note: "Sold out" });
  expect(changesOf([{ add: { item: { ...NEW_ITEM, kind: "accessory", name: "Sleeves" }, copies: 1, each: null, note: "" } }], [])[0]).toEqual({ do: "add", to: { kind: "accessory", name: "Sleeves" }, quantity: 1, price: null, note: "" });
  expect(changesOf([{ line: "2", change: { what: "gone", copies: 1, note: "", back: 320, day: "2026-12-01" } }, { money: { kind: "other", cents: -100, day: "2026-12-02", note: "" } }], [line()]))
    .toEqual([{ do: "remove", line: "2", quantity: 1, refund: "3.20", date: "2026-12-01", note: "" }, { do: "other", amount: "-1.00", date: "2026-12-02", line: null, note: "" }]);
});

test("copies that never came can not be changed", () => {
  expect(lineOf(line({ never_came: 1 }), "EUR")).toMatchObject({ here: 1, ordered: 1, each: 320, all: 320 });
});

test("what was changed is said in words", () => {
  const was = { kind: "changed" as const, date: "2026-12-01", quantity: 2, was: item("Emerald Dragon 5", "DS15-EN005"), was_amount: "6.40", amount: null, note: "" };
  expect(lineChanges(line({ item: item("Emerald Dragon 5", "DS15-DE005", "DE"), changes: [was] }), "EUR")).toEqual(["German instead of English"]);
  expect(lineChanges(line({ item: item("Silent Dragon 2", "DS12-EN002"), changes: [{ ...was, kind: "replaced" }] }), "EUR")).toEqual(["Instead of Emerald Dragon 5"]);
  const gone = { entry_id: "x", reason: "not_sent" as const, date: "2026-12-04", copies: 1, amount: "3.20", currency: "EUR", note: "Not available" };
  expect(lineChanges(line({ gone: [gone], never_came: 1 }), "EUR")).toEqual(["1 of 2 missing"]); // the money stands beside it
  expect(lineChanges(line({ gone: [gone, { ...gone, reason: "cancelled", amount: null, note: "Torn" }], never_came: 2 }), "EUR")).toEqual(["Missing. Torn"]);
  expect(lineChanges(line({ gone: [{ ...gone, copies: 0, reason: "refund", note: "Bent" }] }), "EUR")).toEqual(["€3.20 back on 4 Dec 2026. Bent"]);
  expect(wantedWords(line(), { what: "gone", copies: 1, note: "" }, "EUR")).toBe("1 of 2: Missing");
});

test("what came back for a line is not proposed again", () => {
  const gone = { entry_id: "x", reason: "refund" as const, date: "2026-12-04", copies: 0, amount: "1.00", currency: "EUR", note: "" };
  expect(lineOf(line({ gone: [gone, { ...gone, reason: "not_sent", copies: 1, amount: "3.20" }] }), "EUR").back).toBe(100);
  expect(lineOf(line({ gone: [{ ...gone, currency: "USD" }] }), "EUR").back).toBeNull();
  expect(lineOf(line(), "EUR").back).toBe(0);
});
