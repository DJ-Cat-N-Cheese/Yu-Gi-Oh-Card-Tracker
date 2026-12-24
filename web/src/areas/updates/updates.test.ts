import { expect, test } from "vitest";

import { allChanges, linesOfRepair } from "./changes";
import { type CatalogQuestion, countOf, type LeftOut, type RepairQuestion } from "./data";
import { leftOutWhat, leftOutWhy } from "./leftOut";
import { doneText, groupQuestions, idsOf, scanOf, someText, withImages, withPictures } from "./questions";
import { withoutNotSaved } from "./words";

const ask = (id: string, more: Partial<CatalogQuestion>): CatalogQuestion => ({ id, kind: "printing", card_id: 1, name: "Oracle", languages: ["en"], reason: "one source", seen: "2026-12-22", ...more }) as CatalogQuestion;
const entry = (id: string, more: object) => ({ id, card_id: 2, name: "Golem", copies: 3, reason: "other rarity", language: null, field: null, current: { set_code: "A-E1", rarity: "New" }, proposed: null, options: [], suggested: false, ...more });

test("one answer for a whole group names every question, and says a shared reason once", () => {
  const [group] = groupQuestions([ask("a", { set_code: "A-1", rarity: "Rare" }), ask("b", { set_code: "A-2" })], []);
  expect(group).toMatchObject({ title: "New printings", reason: "one source", all: { label: "Add all" } });
  expect(idsOf(group!.none.send)).toEqual(["a", "b"]);
  expect(group!.questions.map(({ detail, reason }) => [detail, reason])).toEqual([["A-1 · Rare", ""], ["A-2", ""]]);
});

test("where something has to be chosen there is no answer that changes the whole group", () => {
  const topic = { topic: "stock", title: "Common or Short Print", quiet: false, copies: 6, entries: [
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
    "A-EN1 · Rare | Comes out on 1 February 2027", "B-EN1 · Rare | Not confirmed: release date unknown",
    "ATK: 1200, the source has 1300 | Your change stays", "D-EN1 · “2” | YGOPRODeck has no real rarity yet",
  ]);
});

test("a card that could not be corrected is put right on its own page, or left as it is", () => {
  const [group] = groupQuestions([], [{ topic: "left", title: "Could not be corrected automatically", quiet: false, copies: 3, entries: [entry("x", {}), entry("y", { current: { set_code: "", rarity: "" } })] } as RepairQuestion]);
  expect(group!.questions.map(({ detail, yes, no, onCard }) => [detail, yes.length, no.label, onCard])).toEqual([["A-E1 · New", 0, "Leave as it is", true], ["", 0, "Leave as it is", true]]);
  expect(group).toMatchObject({ none: { label: "Leave all as they are" } });
  expect(group!.all).toBeUndefined();
  expect(doneText("Leave as it is", 1, "Golem")).toBe("Left as it is: Golem");
});

test("a copy whose code and language do not match: every answer says which of the two is wrong", () => {
  const now = { set_code: "A-EN1", rarity: "Rare", language: "DE" };
  const [group] = groupQuestions([], [{ topic: "language", title: "Set code and language do not match", quiet: false, copies: 3, entries: [
    entry("x", { current: now, options: [{ ...now, set_code: "A-DE1" }, { ...now, language: "EN" }] })] } as RepairQuestion]);
  const question = group!.questions[0]!;
  expect(question.yes.map(({ label }) => label)).toEqual(["A-DE1", "Copy is English"]);
  expect(question.outcomes.map(({ changes }) => changes.map(({ name, from, to }) => [name, from, to]))).toEqual([[["Set code", "A-EN1", "A-DE1"]], [["Language", "German", "English"]]]);
});

test("with a suggestion one press answers all, and says what it does", () => {
  const now = { set_code: "A-1", rarity: "Rare", language: "DE" };
  const one = (id: string, code: string) => entry(id, { suggested: true, copies: 1, current: { ...now, set_code: code }, options: [{ ...now, set_code: "A-DE1" }, { ...now, set_code: code, language: "EN" }] });
  const [group, german] = groupQuestions([], [
    { topic: "other_code:DE", title: "German copies with an English code", quiet: false, copies: 2, entries: [one("x", "A-1"), one("y", "A-2")] },
    { topic: "other_language:DE", title: "English copies with a German code", quiet: false, copies: 1, entries: [one("z", "A-3")] }] as RepairQuestion[]);
  expect([group!.suggested, group!.all!.label, german!.all!.label]).toEqual([true, "Use the German code for all", "All are German"]);
  expect(group!.all!.send.answers).toEqual(["x", "y"].map((id) => ({ topic: "other_code:DE", decision: "fix", ids: [id], choice: 0 })));
  expect(group!.questions[0]!.yes.map(({ label }) => label)).toEqual(["A-DE1", "Copy is English"]);
  expect(group!.questions[0]!.outcomes).toHaveLength(1);
  expect(group!.questions[0]!.owned).toBeUndefined();
  expect(["Use the German code for all", "All are German"].map((label) => someText(label, 3))).toEqual(["Use the German code for 3", "3 are German"]);
});

test("a repair that is refused does not speak of saving", () => {
  expect(withoutNotSaved("Not saved. the catalog is being checked at the moment")).toBe("The catalog is being checked at the moment");
  expect(withoutNotSaved("The server cannot be reached")).toBe("The server cannot be reached");
});

test("very many corrections are one question, with one answer for all of them", () => {
  const [group] = groupQuestions([], [{ topic: "many", title: "Very many corrections at once", quiet: false, copies: 300, entries: [entry("m", { card_id: 0, name: "120 printings", copies: 300, current: { set_code: "", rarity: "" }, reason: "for example A-G1 Rare → A-DE1 Rare" })] } as RepairQuestion]);
  const question = group!.questions[0]!;
  expect([question.name, question.card, question.reason || group!.reason]).toEqual(["120 printings", undefined, "for example A-G1 Rare → A-DE1 Rare"]);
  expect(question.yes).toEqual([{ label: "Correct all", send: { about: "repair", answers: [{ topic: "many", decision: "fix", ids: ["m"] }] } }]);
});

test("chosen artworks go with the answer, long texts are for reading side by side", () => {
  const [texts, artwork] = groupQuestions([ask("a", { kind: "artwork", image_ids: [5, 6] }), ask("t", { kind: "field", field: "desc", current: "a".repeat(80), proposed: "b".repeat(80) })], []);
  expect(withImages(artwork!.questions[0]!.yes[0]!.send, [6]).answers[0]).toMatchObject({ id: "a", decision: "accept", image_ids: [6] });
  expect(texts!.questions[0]).toMatchObject({ detail: "Text", texts: { mine: "a".repeat(80) } });
});

const linesOf = (kind: Partial<CatalogQuestion>) => groupQuestions([ask("a", kind)], [])[0]!.questions[0]!.outcomes.map(({ title, changes }) => [title, ...changes.map(({ of, name, from, to }) => [of, name, from, to].filter(Boolean))].filter(Boolean));

test("each kind of question about news says what is there now and what is there after", () => {
  expect(linesOf({ set_code: "A-1", rarity: "Rare", set_name: "Alpha" })).toEqual([[["Set code", "A-1"], ["Rarity", "Rare"], ["Set", "Alpha"]]]);
  expect(groupQuestions([ask("a", { set_code: "A-1" })], [])[0]!.questions[0]!.outcomes[0]!.changes[0]).toEqual({ name: "Set code", to: "A-1", marks: true });
  expect(groupQuestions([ask("a", { kind: "unlisted", set_code: "A-1", copies: 2 })], [])[0]!.questions[0]).toMatchObject({ outcomes: [{ changes: [{ name: "Set code", from: "A-1" }] }], owned: "Cannot be removed while 2 copies are in your collection" });
  expect(linesOf({ kind: "field", field: "level", current: 4, proposed: 5 })).toEqual([[["Level", "4", "5"]]]);
  expect(linesOf({ kind: "field", field: "archetype", current: null, proposed: "Owl" })).toEqual([[["Archetype", "Owl"]]]);
  expect(linesOf({ kind: "renumbered", current: 12, proposed: 99 })).toEqual([["Same card", ["Number at YGOPRODeck", "12", "99"]], ["Another card", ["Further card", "Oracle, 99"]]]);
  expect(linesOf({ kind: "many_changes", current: 14000, proposed: 13000, examples: [{ card_id: 3, name: "Golem", field: "atk", current: 100, proposed: 200 }, { card_id: 4, name: "Owl", field: "id", current: 4, proposed: null }] }))
    .toEqual([[["Cards", "14,000", "13,000"]], ["For example", ["Golem", "ATK", "100", "200"], ["Owl", "Card", "4"]]]);
  expect(linesOf({ kind: "many_changes" })).toEqual([[["Card database", "last download", "this download"]]]);
});

test("artworks: those that are there, and with them the chosen ones", () => {
  const { images, ...question } = groupQuestions([ask("a", { kind: "artwork", set_code: "A-1", rarities: ["Rare"], current_images: [4], image_ids: [5, 6] })], [])[0]!.questions[0]!;
  expect([question.stays, images]).toEqual(["A-1 · Rare", [5, 6]]);
  const after = (chosen: number[]) => withPictures({ ...question, images }, chosen)[0]!.changes[0];
  expect(after([6])).toEqual({ name: "Artworks", from: { pictures: [4] }, to: { pictures: [4], choice: { chosen: [6], of: 2 } } });
  const { pictures: _, ...older } = question;
  expect(withPictures({ ...older, images }, [])[0]!.changes[0]).toMatchObject({ from: { text: "those it has now" }, to: { text: "the same", choice: { of: 2 } } });
});

const repairs = (topic: string, ...entries: object[]) => groupQuestions([], [{ topic, title: topic, quiet: false, copies: 3, entries: entries.map((more, at) => entry(`${at}`, more)) } as RepairQuestion])[0]!;
const printing = (set_code: string, rarity: string) => ({ set_code, rarity });

test("a correction shows only what changes, one after for each choice, and what the copies do", () => {
  const [one] = repairs("stock", { current: printing("A-E1", "Common"), options: [printing("A-E1", "Rare"), printing("A-E1", "Short Print")] }).questions;
  expect(one).toMatchObject({ stays: "A-E1", owned: "3 copies in your collection move along" });
  expect(one!.outcomes.map(({ changes }) => changes.map(({ name, from, to }) => [name, from, to]))).toEqual([[["Rarity", "Common", "Rare"]], [["Rarity", "Common", "Short Print"]]]);
  const [joined] = repairs("stacks", { copies: 1, current: printing("A-E1", "Rare"), options: [printing("A-EN1", "Rare")] }).questions;
  expect(joined).toMatchObject({ stays: "Rare", owned: "1 copy in your collection moves along, into one stack with those that are there", outcomes: [{ changes: [{ name: "Set code", from: "A-E1 and A-EN1", to: "A-EN1" }] }] });
  const left = repairs("left", { wanted: printing("A-EN1", "New") }, {}, { current: printing("", ""), copies: 0 }).questions.map(({ outcomes }) => outcomes[0]!.changes.map(({ name, from, to }) => [name, from, to]));
  expect(left).toEqual([[["Set code", "A-E1", "A-EN1"]], [["Printing", "A-E1, New", "stays as it is"]], [["Card", "as it is", "stays as it is"]]]);
});

const words = ({ summary }: { summary: readonly { name: string; from?: unknown; to?: unknown; more?: string }[] }) => summary.map(({ name, from, to: after, more }) => [name, from, after, more].filter(Boolean).join(" "));

test("the head of a group has the same now and after for all of it", () => {
  const to = (...options: object[]) => ({ current: printing("A-E1", "Common"), options });
  expect(words(repairs("stock", to(printing("A-E1", "Rare")), to(printing("A-E1", "Rare"))))).toEqual(["Rarity Common Rare"]);
  expect(words(repairs("stock", to(printing("A-E1", "Rare")), to(printing("A-E1", "Rare")), to(printing("A-E1", "Super Rare"))))).toEqual(["Rarity Common Rare and 1 more"]);
  expect(words(repairs("stock", to(printing("A-E1", "Rare"), printing("A-E1", "Super Rare")), to(printing("A-E1", "Rare"), printing("A-E1", "Super Rare"))))).toEqual(["Rarity Common the one you choose"]);
  expect(words(repairs("stock", to(printing("A-E1", "Rare"))))).toEqual([]); // one question says it itself
  const news = (kind: "printing" | "unlisted") => words(groupQuestions([ask("a", { kind, set_code: "A-1" }), ask("b", { kind, set_code: "A-2" })], [])[0]!);
  expect([news("printing"), news("unlisted")]).toEqual([["Catalog 2 printings"], ["Catalog 2 printings"]]);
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
  expect(linesOfRepair([{ kind: "wrong", card_id: 1, name: "Owl", before: ["A-EN1", "Rare"], after: null, copies: 0 }])[0]).toMatchObject({ before: "A-EN1 Rare", after: "removed" });
});

test("a ban list says what it changed, and whether its day is the one from which it counts", () => {
  const list = { id: "b", at: "2026-12-22T06:00:00Z", family: "OCG", date: "2026-12-22", is_seen: true, is_first: false, cards: 180, added: 1, removed: 0, changed: 12, undone: null };
  const lines = allChanges([], [], [list, { ...list, id: "a", at: "2026-12-21T06:00:00Z", family: "TCG", date: "2026-10-19", is_seen: false, is_first: true }]);
  expect(lines.map(({ title, since }) => [title, since])).toEqual([["OCG ban list, 1 card added, 12 changed", "Seen on 22 Dec"], ["TCG ban list, 180 cards", "Valid from 19 Oct"]]);
});

const scan = (scan_id: string, card_id: number, set_code: string, rarity: string) => ({ scan_id, card_id, set_code, rarity, language: "EN", first_edition: false, image_id: 2, scans: 1, poor: 0 });

test("the photo of the printing in question is offered, also if only its rarity is stored differently", () => {
  const [group] = groupQuestions([ask("a", {})], [{ topic: "stock", title: "x", quiet: false, copies: 3, entries: [entry("x", { options: [{ set_code: "A-EN1", rarity: "New" }] })] } as RepairQuestion]);
  const question = group!.questions[0]!;
  expect(scanOf(question, [scan("other card", 3, "A-E1", "New"), scan("other code", 2, "A-E2", "New")])).toBeUndefined();
  expect(scanOf(question, [scan("rare", 2, "a-e1", "Rare"), scan("new", 2, "A-E1", "New")])?.scan_id).toBe("new");
  expect(scanOf(question, [scan("rare", 2, "A-E1", "Rare")])?.scan_id).toBe("rare");
  expect(scanOf(groupQuestions([ask("a", {})], [])[0]!.questions[0]!, [scan("s", 1, "A-E1", "New")])).toBeUndefined();
});

test("quiet questions count only where one looks for them", () => {
  const groups = [{ quiet: false, entries: [1, 2] }, { quiet: true, entries: [3, 4, 5] }] as unknown as RepairQuestion[];
  expect([countOf(groups, false), countOf(groups, true)]).toEqual([2, 3]);
});
