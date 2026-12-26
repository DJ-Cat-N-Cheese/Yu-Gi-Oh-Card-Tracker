import type { components } from "../../api/schema";
import { aroundChange } from "../../ui/changedPart";
import { counted } from "../../ui/Figures";
import type { NowThen, Outcome } from "../../ui/NowAfter";
import { fieldName, fieldText } from "./words";
import type { CatalogQuestion, RepairQuestion } from "./data";

/** What is sent for one answer or for a whole group. The same content is the same change. */
export type Answers =
  | { about: "updates"; answers: components["schemas"]["Answer"][] }
  | { about: "repair"; answers: components["schemas"]["RepairAnswer"][] };

/** A button of a question, and what it sends. */
export interface Choice {
  label: string;
  send: Answers;
}

export interface Question {
  id: string;
  /** Undefined: it is not about one card. */
  card?: number;
  name: string;
  /** All of it in one line, for the window and the tick box. */
  detail: string;
  /** What does not change, but says which printing it is about. */
  stays: string;
  /** Now and after: one for each answer that changes something. */
  outcomes: readonly Outcome[];
  /** What happens to the own copies. */
  owned?: string;
  /** The pictures this code has now, for a choice of further ones. */
  pictures?: readonly number[];
  /** The printing it is about, as it is stored now. */
  now?: PrintingNow;
  /** Two long texts to read side by side. */
  texts?: { mine: string; theirs: string };
  reason: string;
  /** Pictures to choose from; the choice then goes with `yes`. */
  images: number[];
  /** The first is the one that changes something; there can be several, or none. */
  yes: Choice[];
  no: Choice;
  /** Nothing to choose from: it can only be put right on the page of the card. */
  onCard?: boolean;
}

export interface Group {
  id: string;
  title: string;
  /** The same for all questions, so it is said once. */
  reason?: string;
  /** One answer fits all of them. The list is folded and everything in it ticked. */
  suggested: boolean;
  /** The same now and after for the whole group. */
  summary: readonly NowThen[];
  questions: Question[];
  all?: Choice;
  none: Choice;
  /** The same two for the ticked ones. */
  some: (ids: ReadonlySet<string>) => { all?: Choice; none: Choice };
}

type PrintingNow = RepairQuestion["entries"][number]["options"][number];
type Scans = components["schemas"]["PictureOverview"]["scans"];
/** An own photo of this printing. Its rarity may be the very thing in question, so another one does as well. */
export function scanOf({ card, now }: Question, scans: Scans): Scans[number] | undefined {
  if (!now) return undefined;
  const same = scans.filter(({ card_id, set_code }) => card_id === card && set_code.toUpperCase() === now.set_code.toUpperCase());
  return same.find(({ rarity }) => rarity === now.rarity) ?? same[0];
}

type Kind = CatalogQuestion["kind"];
interface Words {
  title: string;
  yes?: string;
  no: string;
  all?: string;
  none: string;
}

const KINDS: Record<Kind, Words> = {
  many_changes: { title: "Unusual download", yes: "Take over", no: "Leave out", none: "Leave out all" },
  renumbered: { title: "New card number", yes: "Same card", no: "Another card", none: "All are other cards" },
  field: { title: "Different values", yes: "Use new", no: "Keep mine", all: "Use all new", none: "Keep all mine" },
  unlisted: { title: "Printings in doubt", yes: "Remove", no: "Keep", all: "Remove all", none: "Keep all" },
  printing: { title: "New printings", yes: "Add", no: "Leave out", all: "Add all", none: "Leave out all" },
  artwork: { title: "Which artwork?", yes: "Add", no: "Keep mine", none: "Keep all mine" },
};
const LONG = 90;

interface Printing { set_code?: string | null; rarity?: string | null; set_name?: string | null; language?: string | null }
const LANGUAGES = new Intl.DisplayNames("en", { type: "language" });
const PARTS = [["set_code", "Set code"], ["rarity", "Rarity"], ["set_name", "Set"], ["language", "Language"]] as const;
/** The values of a printing that differ; without `to` it goes away, without `from` it is new. */
function printingChanges(from: Printing | undefined, to: Printing | undefined): NowThen[] {
  return PARTS.flatMap(([key, name]) => {
    const [old, now] = [from, to].map((one) => (key === "language" && one?.language ? LANGUAGES.of(one.language) : one?.[key]));
    if ((old ?? "") === (now ?? "")) return [];
    return [{ name, ...(old && { from: old }), ...(now && { to: now }), marks: key === "set_code" }];
  });
}

const TEXTS = new Set(["name", "desc"]);
const isEmpty = (value: unknown): boolean => value === null || value === undefined || value === "" || (Array.isArray(value) && value.length === 0);
type Value = CatalogQuestion["current"];
/** Two values of a card. Long ones only around the place where they differ; "Compare" has all of them. */
function valueChange(field: string | null | undefined, current: Value | undefined, proposed: Value | undefined): NowThen {
  const texts = { from: fieldText(current), to: fieldText(proposed) };
  const { from, to } = isEmpty(current) || isEmpty(proposed) || texts.from.length + texts.to.length <= LONG ? texts : aroundChange(texts.from, texts.to);
  return { name: fieldName(field), ...(!isEmpty(current) && { from: short(from) }), ...(!isEmpty(proposed) && { to: short(to) }), marks: TEXTS.has(field ?? "") };
}
const short = (text: string): string => (text.length > 2 * LONG ? `${text.slice(0, LONG)} …` : text);

function outcomesOf(question: CatalogQuestion): Outcome[] {
  const { kind, name, current, proposed, field, examples } = question;
  if (kind === "printing") return [{ changes: printingChanges(undefined, question) }];
  if (kind === "unlisted") return [{ changes: printingChanges(question, undefined) }];
  if (kind === "field") return [{ changes: [valueChange(field, current, proposed)] }];
  if (kind === "renumbered") {
    const [old, now] = [fieldText(current), fieldText(proposed)];
    return [
      { title: "Same card", changes: [{ name: "Number at YGOPRODeck", from: old, to: now }] },
      { title: "Another card", changes: [{ name: "Further card", to: `${name}, ${now}` }] },
    ];
  }
  if (kind === "many_changes") {
    const count = (value: Value | undefined) => (typeof value === "number" ? value.toLocaleString("en-US") : undefined);
    const [old, now] = [count(current), count(proposed)];
    // A question from before the numbers were kept.
    if (!old || !now) return [{ changes: [{ name: "Card database", from: "last download", to: "this download" }] }];
    return [{ changes: [{ name: "Cards", from: old, to: now }] }, ...(examples.length > 0 ? [{ title: "For example", changes: examples.map(exampleChange) }] : [])];
  }
  return []; // artworks: see `withPictures`
}

function exampleChange({ name, field, current, proposed }: CatalogQuestion["examples"][number]): NowThen {
  if (field === "id") return { of: name, name: "Card", from: fieldText(current) };
  return { of: name, ...valueChange(field, current, proposed) };
}

/** The artworks of a code with those that are chosen. */
export function withPictures({ outcomes, images, pictures }: Question, chosen: readonly number[]): readonly Outcome[] {
  if (images.length === 0) return outcomes;
  const choice = { chosen, of: images.length };
  // Older questions do not say which ones the code has.
  if (!pictures?.length) return [{ changes: [{ name: "Artworks", from: { pictures: [], text: "those it has now" }, to: { pictures: [], text: "the same", choice } }] }];
  return [{ changes: [{ name: "Artworks", from: { pictures }, to: { pictures, choice } }] }];
}

function ofUpdate(question: CatalogQuestion): Question {
  const { id, kind, set_code, rarity, rarities, field, current, proposed } = question;
  const words = KINDS[kind];
  const send = (decision: "accept" | "dismiss"): Answers => ({ about: "updates", answers: [{ id, decision, image_ids: [] }] });
  const [mine, theirs] = [fieldText(current), fieldText(proposed)];
  const isLong = kind === "field" && mine.length + theirs.length > LONG;
  const value = kind === "field" ? (isLong ? fieldName(field) : `${fieldName(field)}: ${mine} → ${theirs}`) : kind === "renumbered" ? `${mine} → ${theirs}` : "";
  return {
    id,
    ...(question.card_id > 0 && { card: question.card_id }),
    name: question.name,
    detail: [set_code, rarity ?? rarities?.join(", "), value].filter(Boolean).join(" · "),
    ...(isLong && { texts: { mine, theirs } }),
    ...(kind === "unlisted" && set_code && { now: { set_code, rarity: rarity ?? "" } }),
    stays: kind === "artwork" ? [set_code, rarities?.join(", ")].filter(Boolean).join(" · ") : "",
    outcomes: outcomesOf(question),
    ...(question.copies > 0 && { owned: `Cannot be removed while ${counted(question.copies, "copy")} ${question.copies === 1 ? "is" : "are"} in your collection` }),
    ...(question.current_images && { pictures: question.current_images }),
    reason: question.reason,
    images: kind === "artwork" ? (question.image_ids ?? []) : [],
    yes: words.yes ? [{ label: words.yes, send: send("accept") }] : [],
    no: { label: words.no, send: send("dismiss") },
  };
}

function ofRepair(topic: string, entry: RepairQuestion["entries"][number]): Question {
  const { id, field, current, proposed, options } = entry;
  const answer = (decision: "fix" | "keep", choice?: number): Answers => ({ about: "repair", answers: [{ topic, decision, ids: [id], ...(choice !== undefined && { choice }) }] });
  const now = isPrinting(current) ? current : undefined;
  const suggested = entry.suggested ? options.slice(0, 1) : options;
  const [mine, theirs] = now ? ["", ""] : [fieldText(current as CatalogQuestion["current"]), fieldText(proposed)];
  const isLong = mine.length + theirs.length > LONG;
  const isMany = topic === "many";
  const onCard = now !== undefined && options.length === 0 && !isMany;
  return {
    id,
    ...(!isMany && { card: entry.card_id }),
    name: entry.name,
    detail: now ? [now.set_code, now.rarity].filter(Boolean).join(" · ") : isLong ? fieldName(field) : `${fieldName(field)}: ${mine} → ${theirs}`,
    ...(isLong && { texts: { mine, theirs } }),
    ...(now && !isMany && { now }),
    stays: now ? unchanged(now, topic === "left" ? [entry.wanted ?? undefined] : options) : "",
    outcomes: now ? printingOutcomes(topic, now, { ...entry, options: suggested }) : [{ changes: [valueChange(field, current as Value, proposed)] }],
    ...(entry.copies > (now?.language ? 1 : 0) && { owned: ownedText(topic, entry.copies) }),
    reason: entry.reason,
    images: [],
    yes: isMany ? [{ label: "Correct all", send: answer("fix") }] : now
      ? options.map((option, at) => ({ label: [option.set_code !== now.set_code && option.set_code, option.rarity !== now.rarity && option.rarity, option.language !== now.language && option.language && `Copy is ${LANGUAGES.of(option.language)}`].filter(Boolean).join(" ") || "Correct", send: answer("fix", at) }))
      : [{ label: "Use new", send: answer("fix") }],
    no: { label: topic === "left" ? "Leave as it is" : "Keep mine", send: answer("keep") },
    ...(onCard && { onCard }),
  };
}

/** The code or the rarity, where no answer changes it. */
function unchanged(now: PrintingNow, options: readonly (PrintingNow | undefined)[]): string {
  return (["set_code", "rarity"] as const).filter((key) => options.length > 0 && options.every((option) => option?.[key] === now[key])).map((key) => now[key]).filter(Boolean).join(" · ");
}

function printingOutcomes(topic: string, now: PrintingNow, { options, wanted }: RepairQuestion["entries"][number]): Outcome[] {
  if (topic === "many") return [];
  if (topic === "left") {
    if (wanted) return [{ title: "Would be corrected like this", changes: printingChanges(now, wanted) }];
    const all = [now.set_code, now.rarity].filter(Boolean).join(", ");
    return [{ changes: [{ name: all ? "Printing" : "Card", from: all || "as it is", to: "stays as it is" }] }];
  }
  return options.map((option) => {
    const changes = printingChanges(now, option);
    if (topic !== "stacks") return { changes };
    // The right printing is there already: two stacks become one.
    return { changes: changes.map(({ name, from, to }) => ({ name, from: `${String(from ?? "none")} and ${String(to)}`, ...(to && { to }) })) };
  });
}

function ownedText(topic: string, count: number): string {
  const copies = `${counted(count, "copy")} in your collection`;
  if (topic === "left") return `${copies} ${count === 1 ? "stays as it is" : "stay as they are"}`;
  return `${copies} ${count === 1 ? "moves" : "move"} along${topic === "stacks" ? ", into one stack with those that are there" : ""}`;
}

/** One line for each name of a value: what most of them have, and how many others there are. */
function summaryOf(questions: readonly Question[]): NowThen[] {
  const lines = new Map<string, Map<string, { change: NowThen; count: number }>>();
  let whole = 0;
  for (const { outcomes, images } of questions) {
    const changes = outcomes[0]?.changes ?? [];
    if (images.length > 0 || outcomes.some(({ title }) => title) || changes.length === 0) return [];
    if (changes.every(({ from }) => from === undefined) || changes.every(({ to }) => to === undefined)) whole++;
    for (const change of outcomes.length > 1 ? severalChoices(outcomes) : changes) {
      const key = JSON.stringify([change.from, change.to]);
      const same = lines.get(change.name) ?? new Map<string, { change: NowThen; count: number }>();
      same.set(key, { change, count: (same.get(key)?.count ?? 0) + 1 });
      lines.set(change.name, same);
    }
  }
  // Whole printings that come or go: how many says more than one of them.
  if (whole === questions.length && lines.has("Set code")) {
    const printings = counted(whole, "printing");
    return [questions[0]!.outcomes[0]!.changes[0]!.from === undefined ? { name: "Catalog", to: printings } : { name: "Catalog", from: printings }];
  }
  return [...lines.values()].map((same) => {
    const all = [...same.values()].toSorted((a, b) => b.count - a.count);
    const others = all.reduce((sum, { count }) => sum + count, 0) - all[0]!.count;
    return { ...all[0]!.change, ...(others > 0 && { more: `and ${others.toLocaleString("en-US")} more` }) };
  });
}

/** For the head of a group the choices of one question as one line for each value. */
function severalChoices(outcomes: readonly Outcome[]): NowThen[] {
  const first = new Map(outcomes.flatMap(({ changes }) => changes.map((change) => [change.name, change] as const)));
  return [...first.values()].map((change) => ({ name: change.name, ...(change.from !== undefined && { from: change.from }), to: "the one you choose" }));
}

function isPrinting(value: unknown): value is RepairQuestion["entries"][number]["options"][number] {
  return typeof value === "object" && value !== null && "set_code" in value;
}

function together(answers: readonly Answers[]): Answers {
  const [updates, repairs] = [answers.flatMap((one) => (one.about === "updates" ? one.answers : [])), answers.flatMap((one) => (one.about === "repair" ? one.answers : []))];
  return repairs.length > 0 ? { about: "repair", answers: repairs } : { about: "updates", answers: updates };
}

function group(id: string, title: string, questions: Question[], all: string | undefined, none: string, suggested = false): Group {
  const reason = questions[0]!.reason;
  const isShared = questions.length > 1 && questions.every((question) => question.reason === reason);
  const choices = (about: readonly Question[]) => ({
    // Only where nothing has to be chosen for any of them.
    ...(all && (suggested || about.every(({ yes }) => yes.length === 1)) && { all: { label: all, send: together(about.map(({ yes }) => yes[0]!.send)) } }),
    none: { label: none, send: together(about.map(({ no }) => no.send)) },
  });
  return {
    id,
    title,
    ...(isShared && { reason }),
    suggested,
    summary: questions.length > 1 ? summaryOf(questions) : [],
    questions: isShared ? questions.map((question) => ({ ...question, reason: "" })) : questions,
    ...choices(questions),
    some: (ids) => choices(questions.filter((question) => ids.has(question.id))),
  };
}

/** `other_code:DE`: German copies that have an English code. */
function allText(topic: string): string {
  const [kind, language] = topic.split(":");
  if (language && kind === "other_code") return `Use the ${LANGUAGES.of(language)} code for all`;
  return language && kind === "other_language" ? `All are ${LANGUAGES.of(language)}` : "Correct all";
}

/** What only the owner can decide, by kind: first what is already in the collection. */
export function groupQuestions(updates: readonly CatalogQuestion[], repairs: readonly RepairQuestion[]): Group[] {
  const corrections = repairs.map(({ topic, title, entries }) =>
    group(topic, title, entries.map((entry) => ofRepair(topic, entry)), allText(topic), topic === "left" ? "Leave all as they are" : "Keep all mine", entries.every(({ suggested }) => suggested)));
  const news = (Object.keys(KINDS) as Kind[]).flatMap((kind) => {
    const found = updates.filter((question) => question.kind === kind).map(ofUpdate);
    return found.length > 0 ? [group(kind, KINDS[kind].title, found, KINDS[kind].all, KINDS[kind].none)] : [];
  });
  return [...corrections, ...news];
}

/** The answer with the chosen pictures. */
export function withImages(answers: Answers, images: readonly number[]): Answers {
  return answers.about === "updates" ? { ...answers, answers: answers.answers.map((answer) => ({ ...answer, image_ids: [...images] })) } : answers;
}

const DONE: Record<string, string> = {
  "Take over": "Taken over", "Leave out": "Left out", "Leave out all": "Left out", "Same card": "Same card", "Another card": "Another card", "All are other cards": "Other cards",
  "Use new": "New value taken", "Use all new": "New values taken", "Keep mine": "Kept", "Keep all mine": "Kept", Remove: "Removed", "Remove all": "Removed", "Leave as it is": "Left as it is", "Leave all as they are": "Left as they are", Keep: "Kept", "Keep all": "Kept", Add: "Added", "Add all": "Added",
};
/** What an answer did, for the message: `Added: Oracle`, `Added 42`. A button with a set code or rarity corrects. */
export const doneText = (label: string, count: number, name?: string): string => {
  const done = DONE[label] ?? "Corrected";
  return name ? `${done}: ${name}` : `${done} ${count.toLocaleString("en-US")}`;
};

/** `Add all` for the three that are ticked: `Add 3`. */
export const someText = (label: string, count: number): string => label.replace(/\ball\b( mine)?/i, count.toLocaleString("en-US"));

/** Whose questions these answers are about. */
export const idsOf = (sent: Answers): string[] => (sent.about === "updates" ? sent.answers.map(({ id }) => id) : sent.answers.flatMap(({ ids }) => ids ?? []));
