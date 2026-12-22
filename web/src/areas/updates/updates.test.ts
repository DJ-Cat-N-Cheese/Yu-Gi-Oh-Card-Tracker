import { expect, test } from "vitest";

import { allChanges, linesOfRepair } from "./changes";
import type { CatalogQuestion, LeftOut, RepairQuestion } from "./data";
import { leftOutWhat, leftOutWhy } from "./leftOut";
import { doneText, groupQuestions, idsOf, scanOf, someText, withImages } from "./questions";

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
  // The ticked one needs no choice.
  expect(group!.some(new Set(["x"])).all).toEqual({ label: "Correct all", send: { about: "repair", answers: [{ topic: "stock", decision: "fix", ids: ["x"], choice: 0 }] } });
  expect(idsOf(group!.some(new Set(["y"])).none.send)).toEqual(["y"]);
  expect(["Add all", "Keep all mine", "Use all new", "All are other cards"].map((label) => someText(label, 3))).toEqual(["Add 3", "Keep 3", "Use 3 new", "3 are other cards"]);
});

test("what was not taken over stands there with its reason", () => {
  const lines = ([
    { why: "announced", name: "A", card_id: 1, set_code: "A-EN1", rarity: "Rare", released: "2027-02-01", reason: "released 2027-02-01" },
    { why: "not_confirmed", name: "B", card_id: 2, set_code: "B-EN1", rarity: "Rare", reason: "release date unknown" },
    { why: "own_change", name: "C", card_id: 3, field: "atk", current: 1200, proposed: 1300 },
    { why: "no_rarity", name: "D", card_id: 4, set_code: "D-EN1", rarity: "2" },
  ] as LeftOut[]).map((one) => `${leftOutWhat(one)} | ${leftOutWhy(one)}`);
  expect(lines).toEqual([
    "A-EN1 · Rare | Comes out on 1 February 2027", "B-EN1 · Rare | New card, not confirmed: release date unknown",
    "ATK: 1200, the source has 1300 | Your change stays", "D-EN1 · “2” | YGOPRODeck has no real rarity yet",
  ]);
});

test("a card that could not be corrected is put right on its own page, or left as it is", () => {
  const [group] = groupQuestions([], [{ topic: "left", title: "Could not be corrected automatically", copies: 3, entries: [entry("x", {}), entry("y", { current: { set_code: "", rarity: "" } })] } as RepairQuestion]);
  expect(group!.questions.map(({ detail, yes, no, onCard }) => [detail, yes.length, no.label, onCard])).toEqual([["A-E1 · New", 0, "Leave as it is", true], ["", 0, "Leave as it is", true]]);
  expect(group).toMatchObject({ none: { label: "Leave all as they are" } });
  expect(group!.all).toBeUndefined();
  expect(doneText("Leave as it is", 1, "Golem")).toBe("Left as it is: Golem");
});

test("chosen artworks go with the answer, long texts are for reading side by side", () => {
  const [texts, artwork] = groupQuestions([ask("a", { kind: "artwork", image_ids: [5, 6] }), ask("t", { kind: "field", field: "desc", current: "a".repeat(80), proposed: "b".repeat(80) })], []);
  expect(withImages(artwork!.questions[0]!.yes[0]!.send, [6]).answers[0]).toMatchObject({ id: "a", decision: "accept", image_ids: [6] });
  expect(texts!.questions[0]).toMatchObject({ detail: "Text", texts: { mine: "a".repeat(80) } });
});

test("the languages of one update are one line with the English numbers, and corrections stand between them by time", () => {
  const counts = { cards: 37, printings: 258, fields: 0, prices: 0, review: 0, announced: 0 };
  const run = (id: string, language: string, at: string, more = {}) => ({ id, language, at, summary: "", counts, run: "r", ...more });
  const none = { ...counts, cards: 0, printings: 0 };
  const changes = allChanges([run("u1", "de", "2026-12-22T06:00:01Z", { undone: "x", counts: { ...counts, cards: 0, printings: 1609 } }), run("u3", "fr", "2026-12-22T06:00:02Z", { counts: none }), run("u2", "en", "2026-12-22T06:00:00Z")],
    [{ id: "p", at: "2026-12-23T06:00:00Z", corrected: 1, copies: 1, kinds: {}, undone: false, kept: 0 }]);
  expect(changes.map(({ id, title, isUndone }) => [id, title, isUndone])).toEqual([["p", "1 entry corrected", false], ["u2", "37 cards, 258 printings new", false]]);
  expect(changes[1]!.parts).toEqual([{ id: "u2", language: "en" }, { id: "u1", language: "de" }]);
  // Without English news, the language that has some.
  expect(allChanges([run("u2", "en", "2026-12-22T06:00:00Z", { counts: none }), run("u1", "de", "2026-12-22T06:00:01Z", { counts: { ...none, printings: 4 } })], [])[0]!.title).toBe("4 printings new");
});

test("a message says what was done", () => {
  expect([doneText("Add all", 42), doneText("Leave out", 1, "Oracle"), doneText("A-EN1 Super Rare", 1, "Golem")]).toEqual(["Added 42", "Left out: Oracle", "Corrected: Golem"]);
});

test("a correction says what stood there before", () => {
  expect(linesOfRepair([{ kind: "value", card_id: 1, name: null, before: { atk: 1 }, after: { atk: 2 }, copies: 0 }])[0]).toMatchObject({ name: "Card 1", before: "ATK: 1", after: "ATK: 2" });
});

test("a ban list says what it changed, and whether its day is the one from which it counts", () => {
  const list = { id: "b", at: "2026-12-22T06:00:00Z", family: "OCG", date: "2026-12-22", is_seen: true, is_first: false, cards: 180, added: 1, removed: 0, changed: 12, undone: null };
  const lines = allChanges([], [], [list, { ...list, id: "a", at: "2026-12-21T06:00:00Z", family: "TCG", date: "2026-10-19", is_seen: false, is_first: true }]);
  expect(lines.map(({ title, since }) => [title, since])).toEqual([["OCG ban list, 1 card added, 12 changed", "Seen on 22 Dec"], ["TCG ban list, 180 cards", "Valid from 19 Oct"]]);
});

const scan = (scan_id: string, card_id: number, set_code: string, rarity: string) => ({ scan_id, card_id, set_code, rarity, language: "EN", first_edition: false, image_id: 2, scans: 1, poor: 0 });

test("the photo of the printing in question is offered, also if only its rarity is stored differently", () => {
  const [group] = groupQuestions([ask("a", {})], [{ topic: "stock", title: "x", copies: 3, entries: [entry("x", { options: [{ set_code: "A-EN1", rarity: "New" }] })] } as RepairQuestion]);
  const question = group!.questions[0]!;
  expect(scanOf(question, [scan("other card", 3, "A-E1", "New"), scan("other code", 2, "A-E2", "New")])).toBeUndefined();
  expect(scanOf(question, [scan("rare", 2, "a-e1", "Rare"), scan("new", 2, "A-E1", "New")])?.scan_id).toBe("new");
  expect(scanOf(question, [scan("rare", 2, "A-E1", "Rare")])?.scan_id).toBe("rare");
  expect(scanOf(groupQuestions([ask("a", {})], [])[0]!.questions[0]!, [scan("s", 1, "A-E1", "New")])).toBeUndefined();
});
