import type { components } from "../../api/schema";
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
  detail: string;
  /** The printing it is about, as it is stored now. */
  now?: PrintingNow;
  /** Two long texts to read side by side. */
  texts?: { mine: string; theirs: string };
  copies: number;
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
    copies: 0,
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
  const [mine, theirs] = now ? ["", ""] : [fieldText(current as CatalogQuestion["current"]), fieldText(proposed)];
  const isLong = mine.length + theirs.length > LONG;
  const onCard = now !== undefined && options.length === 0;
  return {
    id,
    card: entry.card_id,
    name: entry.name,
    detail: now ? [now.set_code, now.rarity].filter(Boolean).join(" · ") : isLong ? fieldName(field) : `${fieldName(field)}: ${mine} → ${theirs}`,
    ...(isLong && { texts: { mine, theirs } }),
    ...(now && { now }),
    copies: entry.copies,
    reason: entry.reason,
    images: [],
    yes: now
      ? options.map((option, at) => ({ label: [option.set_code !== now.set_code && option.set_code, option.rarity !== now.rarity && option.rarity].filter(Boolean).join(" ") || "Correct", send: answer("fix", at) }))
      : [{ label: "Use new", send: answer("fix") }],
    no: { label: topic === "left" ? "Leave as it is" : "Keep mine", send: answer("keep") },
    ...(onCard && { onCard }),
  };
}

function isPrinting(value: unknown): value is RepairQuestion["entries"][number]["options"][number] {
  return typeof value === "object" && value !== null && "set_code" in value;
}

function together(answers: readonly Answers[]): Answers {
  const [updates, repairs] = [answers.flatMap((one) => (one.about === "updates" ? one.answers : [])), answers.flatMap((one) => (one.about === "repair" ? one.answers : []))];
  return repairs.length > 0 ? { about: "repair", answers: repairs } : { about: "updates", answers: updates };
}

function group(id: string, title: string, questions: Question[], all: string | undefined, none: string): Group {
  const reason = questions[0]!.reason;
  const isShared = questions.length > 1 && questions.every((question) => question.reason === reason);
  const choices = (about: readonly Question[]) => ({
    // Only where nothing has to be chosen for any of them.
    ...(all && about.every(({ yes }) => yes.length === 1) && { all: { label: all, send: together(about.map(({ yes }) => yes[0]!.send)) } }),
    none: { label: none, send: together(about.map(({ no }) => no.send)) },
  });
  return {
    id,
    title,
    ...(isShared && { reason }),
    questions: isShared ? questions.map((question) => ({ ...question, reason: "" })) : questions,
    ...choices(questions),
    some: (ids) => choices(questions.filter((question) => ids.has(question.id))),
  };
}

/** What only the owner can decide, by kind: first what is already in the collection. */
export function groupQuestions(updates: readonly CatalogQuestion[], repairs: readonly RepairQuestion[]): Group[] {
  const corrections = repairs.map(({ topic, title, entries }) => group(topic, title, entries.map((entry) => ofRepair(topic, entry)), "Correct all", topic === "left" ? "Leave all as they are" : "Keep all mine"));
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
