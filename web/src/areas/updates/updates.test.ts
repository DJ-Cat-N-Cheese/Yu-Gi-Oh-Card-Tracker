import { expect, test } from "vitest";

import { allChanges, linesOfRepair } from "./changes";
import type { CatalogQuestion, RepairQuestion } from "./data";
import { groupQuestions, idsOf, withImages } from "./questions";

const ask = (id: string, more: Partial<CatalogQuestion>): CatalogQuestion => ({ id, kind: "printing", card_id: 1, name: "Oracle", languages: ["en"], reason: "one source", seen: "2026-12-22", ...more }) as CatalogQuestion;
const entry = (id: string, more: object) => ({ id, card_id: 2, name: "Golem", copies: 3, reason: "other rarity", language: null, field: null, current: { set_code: "A-E1", rarity: "New" }, proposed: null, options: [], ...more });

test("one answer for a whole group names every question, and says a shared reason once", () => {
  const [group] = groupQuestions([ask("a", { set_code: "A-1", rarity: "Rare" }), ask("b", { set_code: "A-2" })], []);
  expect(group).toMatchObject({ title: "New printings", reason: "one source", all: { label: "Add all" } });
  expect(idsOf(group!.none.send)).toEqual(["a", "b"]);
  expect(group!.questions.map(({ detail, reason }) => [detail, reason])).toEqual([["A-1 · Rare", ""], ["A-2", ""]]);
});

test("where something has to be chosen there is no answer that changes the whole group", () => {
  const topic = { topic: "stock", title: "Common or Short Print", copies: 6, entries: [
    entry("x", { options: [{ set_code: "A-EN1", rarity: "New" }] }), entry("y", { options: [{ set_code: "A-E1", rarity: "Rare" }, { set_code: "A-EN1", rarity: "Super Rare" }] })] } as RepairQuestion;
  const [group] = groupQuestions([], [topic]);
  expect(group!.all).toBeUndefined();
  expect(group!.questions.map(({ yes }) => yes.map(({ label }) => label))).toEqual([["A-EN1"], ["Rare", "A-EN1 Super Rare"]]);
  expect(group!.questions[1]!.yes[1]!.send).toEqual({ about: "repair", answers: [{ topic: "stock", decision: "fix", ids: ["y"], choice: 1 }] });
  expect(group!.none.send.answers).toHaveLength(2);
});

test("chosen artworks go with the answer, long texts are for reading side by side", () => {
  const [texts, artwork] = groupQuestions([ask("a", { kind: "artwork", image_ids: [5, 6] }), ask("t", { kind: "field", field: "desc", current: "a".repeat(80), proposed: "b".repeat(80) })], []);
  expect(withImages(artwork!.questions[0]!.yes[0]!.send, [6]).answers[0]).toMatchObject({ id: "a", decision: "accept", image_ids: [6] });
  expect(texts!.questions[0]).toMatchObject({ detail: "Text", texts: { mine: "a".repeat(80) } });
});

test("the languages of one update are one line, and corrections stand between them by time", () => {
  const counts = { cards: 1, printings: 2, fields: 0, prices: 0, review: 0, announced: 0 };
  const run = (id: string, language: string, at: string, more = {}) => ({ id, language, at, summary: "", counts, run: "r", ...more });
  const changes = allChanges([run("u1", "de", "2026-12-22T06:00:01Z", { undone: "x" }), run("u2", "en", "2026-12-22T06:00:00Z")], [{ id: "p", at: "2026-12-23T06:00:00Z", corrected: 1, copies: 1, kinds: {}, undone: false, kept: 0 }]);
  expect(changes.map(({ id, title, isUndone }) => [id, title, isUndone])).toEqual([["p", "1 entry corrected", false], ["u2", "1 card, 2 printings new", false]]);
});

test("a correction says what stood there before", () => {
  expect(linesOfRepair([{ kind: "value", card_id: 1, name: null, before: { atk: 1 }, after: { atk: 2 }, copies: 0 }])[0]).toMatchObject({ name: "Card 1", before: "ATK: 1", after: "ATK: 2" });
});
