import type { components } from "../../api/schema";
import { collectionName } from "../../data/openCollection";
import { money } from "../../data/money";
import { counted } from "../../ui/Figures";
import type { IconName } from "../../ui/icons";
import { deckWords, isFields } from "./changes";

export type HistoryEvent = components["schemas"]["HistoryEvent"];
export type EventLine = components["schemas"]["EventLine"];
export type LogEntry = components["schemas"]["HistoryEntry"];

/** Things of the same kind that were done one after the other: 26 cards of one scan, ten saves of one deck. Newest first. */
export type Entry = readonly [HistoryEvent, ...HistoryEvent[]];

const TOGETHER_MS = 15 * 60_000;
const same = (one: readonly string[], other: readonly string[]) => one.length === other.length && one.every((item, at) => item === other[at]);

interface Join {
  key: string;
  /** Small changes to one thing are one entry also if something else happened between them. */
  across: boolean;
}

/** Events with the same key are one entry. Undefined: it stands by itself. */
function joinOf({ kind, undone, source, actor, product, collections, decks, folders, summary, storage_gone }: HistoryEvent): Join | undefined {
  const join = (across: boolean, ...parts: unknown[]) => ({ key: JSON.stringify([kind, undone, source, actor, ...parts]), across });
  const verb = summary.split(" ", 1)[0]!;
  switch (kind) {
    case "added": case "removed": case "moved": case "edited": case "opened":
      if (storage_gone) return undefined;
      return join(false, product, collections, decks);
    case "settings":
      return join(true);
    case "storage": case "collection":
      return ["Created", "Added", "Removed"].includes(verb) ? join(kind === "storage", verb, kind === "storage" && collections) : undefined;
    case "deck":
      if (folders.length > 0) return ["Created", "Updated"].includes(verb) && folders.length === 1 ? join(true, "folder", folders) : undefined;
      if (verb === "Saved" || verb === "Updated") return join(true, "changed", decks);
      return verb === "Created" || verb === "Imported" ? join(false, verb) : undefined;
    default:
      return undefined;
  }
}

const inTime = (newer: HistoryEvent, older: HistoryEvent) => Date.parse(newer.at) - Date.parse(older.until) <= TOGETHER_MS && dayOf(newer.at) === dayOf(older.at);
const touchesSame = (one: HistoryEvent, other: HistoryEvent) => [...one.decks, ...one.folders].some((name) => other.decks.includes(name) || other.folders.includes(name));

export function folded(events: readonly HistoryEvent[]): Entry[] {
  const out: { join: Join | undefined; events: [HistoryEvent, ...HistoryEvent[]] }[] = [];
  for (const event of events) {
    const join = joinOf(event);
    let at = out.length - 1;
    // What happened to the same deck in between keeps its place: changed, deleted, brought back, changed.
    if (join?.across) while (at >= 0 && out[at]!.join?.key !== join.key && inTime(out[at]!.events.at(-1)!, event) && !out[at]!.events.some((one) => touchesSame(one, event))) at--;
    const found = join && out[at];
    if (found && found.join?.key === join.key && inTime(found.events.at(-1)!, event)) found.events.push(event);
    else out.push({ join, events: [event] });
  }
  return out.map((entry) => entry.events);
}

/** What can happen to copies, in the order in which it is told. */
export const CHANGES = ["added", "removed", "moved", "changed"] as const;
export type Change = (typeof CHANGES)[number];

const sum = (entry: Entry, figure: Change) => entry.reduce((total, event) => total + event[figure], 0);
const figuresOf = (entry: Entry) => ({ added: sum(entry, "added"), removed: sum(entry, "removed"), moved: sum(entry, "moved"), changed: sum(entry, "changed") });
/** `+12`, `−3`, and only the number of what neither came nor went. */
export const signed = (change: Change, copies: number): string => `${{ added: "+", removed: "−", moved: "", changed: "" }[change]}${copies.toLocaleString("en-US")}`;

/** The cards of all of them; one card stands there once. */
export function cardsOf(entry: Entry): HistoryEvent["cards"] {
  const cards = new Map<string, HistoryEvent["cards"][number]>();
  for (const event of entry)
    for (const card of event.cards) {
      const key = `${card.card_id} ${card.image_id}`;
      const known = cards.get(key);
      cards.set(key, known ? {
        ...known, change: known.change + card.change, copies: known.copies + card.copies,
        added: known.added + card.added, removed: known.removed + card.removed, moved: known.moved + card.moved, changed: known.changed + card.changed,
      } : card);
    }
  return [...cards.values()];
}

/** `3 cards`, or the name if it was only one card: `2 Dark Magician`. */
function what(entry: Entry, copies: number): string {
  const cards = cardsOf(entry);
  if (cards.length !== 1 || entry.some((event) => event.card_count > 1)) return counted(copies, "card");
  return copies === 1 ? cards[0]!.name : `${copies} ${cards[0]!.name}`;
}

/** `Blue-Eyes` of `Tournament/Blue-Eyes.ydk` */
export const deckName = (path: string) => path.split("/").at(-1)!.replace(/\.ydk$/i, "");

const VERBS: Partial<Record<string, string>> = { scan: "Scanned", import: "Imported" };

export function titleOf(entry: Entry): string {
  const [event] = entry;
  const { added, removed, moved, changed } = figuresOf(entry);
  const { kind, summary, product, deal, storages } = event;
  switch (kind) {
    case "undo":
      if (added > 0 && removed === 0) return `Undone, ${what(entry, added)} back again`;
      if (removed > 0 && added === 0) return `Undone, ${what(entry, removed)} taken out again`;
      if (moved > 0) return `Undone, ${what(entry, moved)} moved back`;
      return changed > 0 && added + removed === 0 ? `Undone, ${what(entry, changed)} changed back` : undoneWords(summary);
    case "opened":
      if (added > 0) return `${VERBS[event.source] ?? "Added"} ${what(entry, added)}${product && ` while opening ${product}`}`;
      return product ? (/^(Opened a|Finished an)\b/.test(summary) ? `${summary.split(" ")[0]} ${product}` : `${summary}: ${product}`) : summary;
    case "bought":
      return deal?.partner ? `Bought from ${deal.partner}` : added > 0 ? `Bought ${what(entry, added)}` : summary;
    case "sold":
      return removed > 0 ? `Sold ${what(entry, removed)}` : summary;
    case "added":
      return `${VERBS[event.source] ?? "Added"} ${what(entry, added)}${removed > 0 ? `, removed ${removed}` : ""}`;
    case "removed":
      return `Removed ${what(entry, removed)}`;
    case "moved":
      if (event.storage_gone && entry.length === 1) return `Deleted the storage ${event.storage_gone}, ${what(entry, moved)} moved`;
      return `Moved ${what(entry, moved)}${entry.every((one) => same(one.storages, storages)) && storages.length === 1 ? ` to ${storages[0]}` : ""}`;
    case "edited":
      if (changed > 0) return `Changed ${what(entry, changed)}`;
      return `Changed ${cardsOf(entry).length === 1 ? cardsOf(entry)[0]!.name : counted(entry.reduce((total, one) => total + one.card_count, 0), "card")}`;
    case "deck":
      return deckTitle(entry);
    case "storage": case "collection": {
      const verb = summary.split(" ", 1)[0]!;
      const things = kind === "storage" ? "storages" : "collections";
      const where = kind === "storage" && event.collections.length === 1 ? ` in ${collectionName(event.collections[0]!)}` : "";
      return entry.length > 1 ? `${verb} ${entry.length} ${things}${where}` : summary;
    }
    case "banlist":
      return banListTitle(summary);
    case "update":
      return event.operation ?? summary;
    case "settings":
      return /^(Create|Update) settings/.test(summary) ? `Changed the settings${times(entry.length)}` : summary;
    default:
      return summary || event.operation || "A change";
  }
}

/** `Ban list TCG 2026-12 changed`. The names stand only in the summary, `Saved banlist TCG_2026-12`. */
function banListTitle(summary: string): string {
  const lists = [...summary.matchAll(/(Undone: |Saved |Created )banlist ([^;]+)/g)];
  const [, verb, name = ""] = lists[0] ?? [];
  if (lists.length !== 1) return "Ban lists changed";
  const list = `ban list ${name.replaceAll("_", " ")}`;
  return verb === "Created " ? `New ${list}` : verb === "Undone: " ? `Undone: ${list}` : `Ban list${list.slice(8)} changed`;
}

/** `Undone: deleted the deck Tide`, and `Done again: ...` where that was undone. */
const undoneWords = (summary: string) => {
  const [, verb = "Undone", done] = /^(Undone|Done again): ([^;]+)/.exec(summary) ?? [];
  return done ? `${verb}: ${plain(done[0]!.toLowerCase() + done.slice(1))}` : verb;
};

const times = (number: number) => (number === 1 ? "" : ` ${number} times`);

function deckTitle(entry: Entry): string {
  const [{ summary, decks, folders }] = entry;
  const [folder] = folders;
  if (folder !== undefined) {
    if (entry.some((event) => event.summary.startsWith("Created "))) return `Created the folder ${folder}`;
    if (summary.startsWith("Updated ")) return `Changed the folder ${folder}${times(entry.length)}`;
    return plain(summary.split("; Updated ")[0]!).replace("deck folder", "the folder");
  }
  const proposal = /\bproposed deck (.+)$/.exec(summary);
  if (proposal && summary.startsWith("Created")) return `Created the deck ${proposal[1]} from a proposal`;
  if (/\b(suggest|propos)/i.test(summary)) return plain(summary.split("; ")[0]!);
  const verb = summary.startsWith("Brought back") ? "Brought back" : (summary.split(" ")[0]!.replace(/^(Saved|Updated)$/, "Changed") || "Changed");
  if (verb === "Created" || verb === "Imported" || decks.length > 1) {
    const number = new Set(entry.flatMap((event) => event.decks)).size;
    if (number > 1) return `${verb} ${number} decks`;
  }
  if (decks.length === 0) return plain(summary);
  const renamed = /^Renamed deck (.+)\.ydk to .+\.ydk in /.exec(summary);
  if (renamed) return `Renamed the deck ${renamed[1]} to ${deckName(decks[0]!)}`;
  const copied = /^Duplicated deck (.+)\.ydk as /.exec(summary);
  if (copied) return `Copied the deck ${deckName(copied[1]!)} as ${deckName(decks[0]!)}`;
  if (verb === "Moved") {
    const to = decks[0]!.split("/").slice(0, -1).join("/");
    return `Moved the deck ${deckName(decks[0]!)} to ${to === "main" || to === "" ? "the main folder" : to}`;
  }
  return `${verb} the deck ${deckName(decks[0]!)}${times(entry.length)}`;
}

interface Part {
  change: Change;
  copies: number;
  pictures: { key: string; picture: number; name: string }[];
  /** Copies whose card is not among the pictures. */
  more: number;
}
const pictureOf = ({ card_id, image_id, name }: HistoryEvent["cards"][number]) => ({ key: `${card_id} ${image_id}`, picture: image_id ?? card_id, name });

/** What was added, removed, moved and changed in an entry, each with its own cards. */
export function partsOf(entry: Entry, most: number): Part[] {
  const cards = cardsOf(entry);
  return CHANGES.flatMap((change) => {
    const copies = sum(entry, change);
    const shown = cards.filter((card) => card[change] > 0).slice(0, most);
    return copies > 0 ? [{ change, copies, pictures: shown.map(pictureOf), more: copies - shown.reduce((total, card) => total + card[change], 0) }] : [];
  });
}

const some = (number: number, one: string) => number > 0 && `${number.toLocaleString("en-US")} ${one}${number === 1 ? "" : "s"}`;

type Hidden = components["schemas"]["EventsHidden"];
/** `5 more under “Show everything”: 3 updates, 2 deck changes`. Empty if nothing is hidden. */
export function hiddenWords(pages: readonly Hidden[]): string {
  const total = (name: keyof Hidden) => pages.reduce((all, page) => all + page[name], 0);
  const [updates, decks, settings, other] = [total("updates"), total("decks"), total("settings"), total("other")];
  const parts = [some(updates, "update"), some(decks, "deck change"), some(settings, "setting"), other > 0 && `${other.toLocaleString("en-US")} other`].filter(Boolean);
  return parts.length > 0 ? `${(updates + decks + settings + other).toLocaleString("en-US")} more under “Show everything”: ${parts.join(", ")}` : "";
}

/** The pictures of an entry: its cards, or what stands for its decks. Several decks show one card each. */
export function picturesOf(entry: Entry): { key: string; picture: number; name: string }[] {
  const cards = cardsOf(entry);
  if (cards.length > 0) return cards.map(pictureOf);
  const decks = new Map<string, number[]>();
  for (const { deck, pictures } of entry.flatMap((event) => event.deck_pictures)) if (!decks.has(deck)) decks.set(deck, pictures);
  if (decks.size === 1) return [...decks].flatMap(([deck, pictures]) => pictures.map((picture) => ({ key: `${picture}`, picture, name: deckName(deck) })));
  return [...decks].map(([deck, [picture]]) => ({ key: deck, picture: picture!, name: deckName(deck) }));
}

/** Older entries of the log have words of the program in them. */
export function plain(summary: string): string {
  const ofDecks = /\bdeck\b/i.test(summary);
  return (ofDecks ? summary.replaceAll(/\bmain\/(?=.)/g, "").replaceAll(/\b(from|to|in) main(?= |$)/g, "$1 the main folder") : summary)
    .replace(" (move_to_main)", ", its decks moved to the main folder")
    .replace(" (delete_contents)", " with its decks")
    .replace(/^(?:Create|Update) settings \w+: /, "Changed settings: ")
    .replace(/^Updated folder style of /, "Changed the folder ")
    .replace(/^Updated deck details of /, "Changed notes, tags or cover of ")
    .replace(/^Updated the ban list of deck /, "Changed the ban list of ")
    .replaceAll(/\b(main|extra|side) \+(\d+)\/-(\d+)/g, (_, section: string, more: string, less: string) =>
      [`${section[0]!.toUpperCase()}${section.slice(1)} Deck`, more !== "0" && `+${more}`, less !== "0" && `−${less}`].filter(Boolean).join(" "))
    .replaceAll(/\.ydk\b/gi, "");
}

const list = (names: readonly string[]) => (names.length < 2 ? (names[0] ?? "") : `${names.slice(0, -1).join(", ")} and ${names.at(-1)}`);
const clock = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit" });

/** Where, when and by whom, in one line. */
export function detailOf(entry: Entry, open?: string | null): string {
  const [event] = entry;
  const from = clock.format(new Date(entry.at(-1)!.at));
  const until = clock.format(new Date(event.until));
  const storages = [...new Set(entry.flatMap((one) => one.storages))];
  const title = titleOf(entry);
  const elsewhere = event.collections.filter((file) => file !== open).map(collectionName);
  const deal = event.deal && [event.deal.copies > 0 && counted(event.deal.copies, "card"), event.deal.total !== null && money(event.deal.total / 100, event.deal.currency)].filter(Boolean).join(" for ");
  return [
    event.undone && (event.kind === "undo" ? "Done again" : "Undone"),
    deal,
    from === until ? from : `${from} to ${until}`,
    event.kind === "banlist" && event.ban_cards > 0 && counted(event.ban_cards, "card"),
    storages.length > 0 && event.kind !== "undo" && !title.endsWith(` to ${storages[0]}`) && `into ${list(storages)}`,
    elsewhere.length > 0 && !["collection", "storage"].includes(event.kind) && `in ${list(elsewhere)}`,
    event.by_key && `by ${event.actor}`,
    event.kind === "update" && event.summary !== title && event.summary,
  ].filter(Boolean).join(", ");
}

const ICON: Record<HistoryEvent["kind"], IconName> = {
  undo: "undo", opened: "sealed", bought: "money", sold: "signOut", collection: "cards", added: "plus", removed: "minus", moved: "forward",
  edited: "edit", storage: "storage", deck: "decks", money: "money", banlist: "list", update: "refresh", settings: "system", other: "history",
};
export const iconOf = ([event]: Entry): IconName => (event.kind === "added" && event.source === "scan" ? "camera" : ICON[event.kind]);

const localDay = new Intl.DateTimeFormat("sv-SE"); // 2026-12-22, in the time of this device
export const dayOf = (iso: string): string => localDay.format(new Date(iso));

const weekday = new Intl.DateTimeFormat("en-GB", { weekday: "long" });
const dayAndMonth = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "long" });
const withYear = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "long", year: "numeric" });

/** `Today`, `22 December` */
export function dayWords(iso: string, now = new Date()): { name: string; date: string } {
  const day = new Date(iso);
  const before = new Date(now);
  before.setDate(now.getDate() - 1);
  const name = dayOf(iso) === localDay.format(now) ? "Today" : dayOf(iso) === localDay.format(before) ? "Yesterday" : weekday.format(day);
  return { name, date: (day.getFullYear() === now.getFullYear() ? dayAndMonth : withYear).format(day) };
}

export interface Day {
  day: string;
  entries: Entry[];
}
export function byDay(entries: readonly Entry[]): Day[] {
  const days: Day[] = [];
  for (const entry of entries) {
    const day = dayOf(entry[0].at);
    if (days.at(-1)?.day === day) days.at(-1)!.entries.push(entry);
    else days.push({ day, entries: [entry] });
  }
  return days;
}

/** The last twelve Mondays at midnight here, the earliest first. */
export function weekStarts(now = new Date(), weeks = 12): Date[] {
  return Array.from({ length: weeks }, (_, at) => new Date(now.getFullYear(), now.getMonth(), now.getDate() - ((now.getDay() + 6) % 7) - 7 * (weeks - 1 - at)));
}

// ---------------------------------------------------------------------------------------------- the full log

export const SOURCES: Record<string, string> = { ui: "App", api: "Program", mcp: "Assistant", import: "Import", scan: "Scan", system: "System", legacy: "Old log" };
export const sourceWord = (source: string | null | undefined): string => SOURCES[source ?? ""] ?? source ?? "";
export const whoOf = ({ actor }: LogEntry): string => (actor?.kind === "api_key" ? `key: ${actor.name}` : (actor?.name ?? ""));

const THINGS: Partial<Record<string, string>> = {
  catalog: "Card catalog", catalog_overlay: "Own changes to cards", catalog_set: "Set", catalog_sets: "Set list", price: "Prices", banlist: "Ban list",
  collection: "Collection", storage: "Storage", storage_image: "Picture of a storage", images: "Card pictures", opening: "Opened product",
  sealed_product: "Sealed product", import_draft: "Import", api_key: "API key", settings: "Settings", backup: "Backup", ledger: "Money", purchase: "Purchase", card: "Card", deck: "Deck", deck_folder: "Deck folder",
};
export const THING_NAMES: Readonly<Record<string, string>> = THINGS as Record<string, string>;
export const thingWord = (type: string): string => THINGS[type] ?? type.replaceAll("_", " ");
export const ACTIONS: Readonly<Record<string, string>> = {
  create: "Created", update: "Changed", delete: "Deleted", rename: "Renamed", move: "Moved", import: "Imported", undo: "Undone", bulk_update: "Changed together", export: "Exported",
};
export const actionWord = (action: string | null | undefined): string => ACTIONS[action ?? ""] ?? (action ?? "").replaceAll("_", " ");

export function whereOf({ entity_type: type, entity_id: id }: LogEntry): string {
  const name = id ?? "";
  if (type === "collection") return collectionName(name);
  if (type === "storage" || type === "storage_image") return name.replace(/\.json\//, ", ");
  if (type === "deck") return `Deck ${deckWords(name)}`;
  return [thingWord(type ?? ""), ["card", "deck_folder", "catalog_set", "purchase", "banlist"].includes(type ?? "") && name].filter(Boolean).join(" ");
}

/** What was done, without what stands under "Where" already. */
export function entryWords({ summary, action, entity_type: type, entity_id: id }: LogEntry): string {
  if (!summary) return [action, id].filter(Boolean).join(" ");
  const start = `${collectionName(id ?? "")}: `;
  return type === "collection" && summary.startsWith(start) ? summary.slice(start.length) : plain(summary);
}

const isShort = (value: unknown) => value === null || (typeof value !== "object" && String(value).length <= 24);
const word = (value: unknown) => (value === null || value === undefined ? "nothing" : value === true ? "yes" : value === false ? "no" : String(value));

/** `2 → 3`, where one thing changed. */
export function changeWords({ before, after }: LogEntry): string {
  let [old, now] = [before, after] as [unknown, unknown];
  if (isFields(old) && isFields(now) && isFields(old.cards) && isFields(now.cards)) {
    const keys = new Set([...Object.keys(old.cards), ...Object.keys(now.cards)]);
    if (keys.size !== 1) return "";
    const [key] = keys;
    const copies = [old.cards[key!], now.cards[key!]].map((row) => (isFields(row) ? Number(row.quantity ?? 0) : 0));
    if (copies[0] !== copies[1]) return `${copies[0]} → ${copies[1]}`;
    [old, now] = [old.cards[key!], now.cards[key!]];
  }
  if (!isFields(old) || !isFields(now)) return "";
  const changed = [...new Set([...Object.keys(old), ...Object.keys(now)])].filter((key) => JSON.stringify(old[key]) !== JSON.stringify(now[key]));
  const [only] = changed;
  return changed.length === 1 && isShort(old[only!] ?? null) && isShort(now[only!] ?? null) ? `${word(old[only!])} → ${word(now[only!])}` : "";
}

/** Before and after as lines, `status: ok`; what is inside something stands further in. */
export function asLines(value: unknown, indent = ""): string {
  if (value === null || value === undefined) return `${indent}nothing`;
  if (typeof value !== "object") return `${indent}${word(value)}`;
  const items: [string, unknown][] = Array.isArray(value) ? value.map((item) => ["-", item]) : Object.entries(value);
  if (items.length === 0) return `${indent}empty`;
  return items
    .map(([key, item]) => {
      const start = `${indent}${key}${Array.isArray(value) ? "" : ":"}`;
      if (typeof item !== "object" || item === null || Object.keys(item).length === 0) return `${start} ${asLines(item)}`;
      return Array.isArray(item) && item.every((one) => typeof one !== "object") ? `${start} ${item.join(", ")}` : `${start}\n${asLines(item, `${indent}  `)}`;
    })
    .join("\n");
}

export function sizeWords(bytes: number): string {
  return bytes < 1_000_000 ? `${Math.max(1, Math.round(bytes / 1000))} kB` : `${(bytes / 1_000_000).toFixed(1)} MB`;
}
