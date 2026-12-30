import { describe, expect, it } from "vitest";

import { plain, asLines, byDay, changeWords, dayWords, detailOf, entryWords, folded, hiddenWords, type HistoryEvent, iconOf, type LogEntry, partsOf, picturesOf, titleOf, weekStarts, whereOf } from "./words";

const card = (card_id: number, change = 1, copies = Math.abs(change)) => ({
  card_id, image_id: null, name: `Card ${card_id}`, change, copies, added: Math.max(change, 0), removed: Math.max(-change, 0), moved: change === 0 ? copies : 0, changed: 0,
});
let number = 0;
function event(more: Partial<HistoryEvent>): HistoryEvent {
  const cards = more.cards ?? [];
  const at = more.at ?? new Date(2026, 11, 22, 18, 4).toISOString();
  return {
    id: `e${number++}`, at, until: at, kind: "added", source: "ui", via: "ui", actor: "admin", by_key: false, collections: ["Main.json"], storages: [], storage_gone: "", decks: [], deck_pictures: [], folders: [],
    product: "", deal: null, added: 0, removed: 0, moved: 0, changed: 0, ban_cards: 0, cards, card_count: cards.length, summary: "", operation: null, entries: 1, undone: false, ...more,
  };
}
const title = (more: Partial<HistoryEvent>) => titleOf([event(more)]);
const time = (minute: number, day = 22) => new Date(2026, 11, day, 18, minute).toISOString();
const deck = (minute: number, summary: string) => event({ at: time(minute), kind: "deck", decks: ["main/Tide.ydk"], summary });
const titles = (...events: HistoryEvent[]) => folded(events).map(titleOf);
const decked = (name: string, pictures: number[], minute = 9) => event({ at: time(minute), kind: "deck", decks: [`main/${name}.ydk`], deck_pictures: [{ deck: `main/${name}.ydk`, pictures }], summary: `Created deck main/${name}.ydk` });

describe("what a person reads", () => {
  it("names one card, and counts several", () => {
    expect(title({ added: 1, cards: [card(1)] })).toBe("Added Card 1");
    expect(title({ added: 3, cards: [card(1, 3)] })).toBe("Added 3 Card 1");
    expect(title({ added: 3, cards: [card(1), card(2, 2)] })).toBe("Added 3 cards");
    expect(title({ added: 1, source: "scan", cards: [card(1)] })).toBe("Scanned Card 1");
    expect(title({ kind: "removed", removed: 2, cards: [card(1, -1), card(2, -1)] })).toBe("Removed 2 cards");
    expect(title({ added: 3, removed: 1, cards: [card(1, 3), card(2, -1)] })).toBe("Added 3 cards, removed 1");
    expect(title({ kind: "moved", moved: 9, storages: ["Binder"], cards: [card(1, 0, 9), card(2, 0, 1)] })).toBe("Moved 9 cards to Binder");
    expect(title({ kind: "edited", cards: [card(1, 0)] })).toBe("Changed Card 1");
  });

  it("tells purchases, sales and openings", () => {
    const deal = { partner: "Example Card Shop", copies: 14, total: 12147, currency: "EUR" };
    const bought = event({ kind: "bought", deal, added: 14 });
    expect(titleOf([bought])).toBe("Bought from Example Card Shop");
    expect(detailOf([bought])).toContain("14 cards for €121.47");
    expect(title({ kind: "sold", removed: 1, cards: [card(1, -1)] })).toBe("Sold Card 1");
    expect(title({ kind: "sold", summary: "Sold Thing a" })).toBe("Sold Thing a");
    expect(title({ kind: "opened", product: "Test Box", added: 11, source: "scan", cards: [card(1), card(2)] })).toBe("Scanned 11 cards while opening Test Box");
    expect(title({ kind: "opened", product: "Test Box", summary: "Opened a sealed product" })).toBe("Opened Test Box");
    expect(title({ kind: "opened", product: "Test Box", summary: "Finished an opening" })).toBe("Finished Test Box");
  });

  it("tells decks, updates and undo", () => {
    expect(title({ kind: "deck", decks: ["Tournament/Tide.ydk"], summary: "Saved deck Tournament/Tide.ydk (main +1/-0)" })).toBe("Changed the deck Tide");
    expect(title({ kind: "deck", decks: ["main/Tide.ydk"], summary: "Deleted deck main/Tide.ydk" })).toBe("Deleted the deck Tide");
    expect(title({ kind: "deck", decks: ["main/Tide.ydk"], summary: "Brought back deck main/Tide.ydk" })).toBe("Brought back the deck Tide");
    expect(title({ kind: "deck", decks: ["Shop/Wave.ydk"], summary: "Renamed deck Tide.ydk to Wave.ydk in Shop" })).toBe("Renamed the deck Tide to Wave");
    expect(title({ kind: "deck", decks: ["main/Tide.ydk"], summary: "Moved deck Tide.ydk from Shop to main" })).toBe("Moved the deck Tide to the main folder");
    expect(title({ kind: "deck", decks: ["main/Tide 2.ydk"], summary: "Duplicated deck main/Tide.ydk as main/Tide 2.ydk" })).toBe("Copied the deck Tide as Tide 2");
    expect(title({ kind: "deck", decks: ["a.ydk", "b.ydk"], summary: "Moved deck a from x to y" })).toBe("Moved 2 decks");
    expect(title({ kind: "update", operation: "Card database refresh", summary: "Catalog (en): 3 changed" })).toBe("Card database refresh");
    expect(detailOf([event({ kind: "update", collections: [], operation: "Card database refresh", summary: "Catalog (en): 3 changed" })])).toBe("18:04, Catalog (en): 3 changed");
    expect(title({ kind: "undo", removed: 3, cards: [card(1, -2), card(2, -1)] })).toBe("Undone, 3 cards taken out again");
    expect(title({ kind: "undo", added: 1, cards: [card(1)] })).toBe("Undone, Card 1 back again");
    expect(title({ kind: "banlist", operation: "Update", summary: "Saved banlist TCG_2026-12" })).toBe("Ban list TCG 2026-12 changed");
    expect(title({ kind: "banlist", summary: "Created banlist OCG" })).toBe("New ban list OCG");
    expect(title({ kind: "banlist", summary: "Created banlist OCG; Saved banlist TCG" })).toBe("Ban lists changed");
    expect(detailOf([event({ kind: "banlist", collections: [], ban_cards: 4, summary: "Saved banlist TCG" })])).toBe("18:04, 4 cards");
    expect(iconOf([event({ source: "scan" })])).toBe("camera");
  });

  it("says where, when and by whom", () => {
    const one = event({ at: time(4), until: time(9), added: 2, storages: ["Box", "Binder"], by_key: true, actor: "Helper", undone: true });
    expect(detailOf([one], "Main.json")).toBe("Undone, 18:04 to 18:09, into Box and Binder, by Helper");
    expect(detailOf([event({ added: 1 })], "Other.json")).toBe("18:04, in Main");
  });
});

describe("at first glance", () => {
  const both = { ...card(3, 2), removed: 1, change: 1, copies: 3 };
  const altered = { ...card(1, 0), moved: 0, changed: 3 };

  it("tells apart what was added, removed, moved and changed", () => {
    const entry = [event({ added: 14, removed: 2, cards: [card(1), card(2), both, card(4, -1)] })] as const;
    expect(partsOf(entry, 2).map(({ change, copies, pictures, more }) => [change, copies, pictures.map(({ name }) => name), more])).toEqual([
      ["added", 14, ["Card 1", "Card 2"], 12], ["removed", 2, ["Card 3", "Card 4"], 0],
    ]);
    expect(partsOf([event({ kind: "edited", cards: [{ ...card(1), added: 0, change: 0, copies: 0 }] })], 8)).toEqual([]);
  });

  it("counts changed copies", () => {
    expect(title({ kind: "edited", changed: 3, cards: [altered] })).toBe("Changed 3 Card 1");
    expect(title({ kind: "undo", changed: 3, cards: [altered] })).toBe("Undone, 3 Card 1 changed back");
  });

  it("says what is hidden", () => {
    const none = { updates: 0, decks: 0, settings: 0, other: 0 };
    expect(hiddenWords([none])).toBe("");
    expect(hiddenWords([{ ...none, updates: 1200, decks: 1 }, { ...none, updates: 1, settings: 1, other: 2 }])).toBe("1,205 more under “Show everything”: 1,201 updates, 1 deck change, 1 setting, 2 other");
  });
});

describe("folding", () => {
  it("makes one entry of a scan, and none of what does not belong together", () => {
    const scan = (minute: number, more: Partial<HistoryEvent> = {}) => event({ at: time(minute), source: "scan", added: 1, cards: [card(minute)], ...more });
    expect(folded([scan(9), scan(6), scan(4)]).map((entry) => entry.length)).toEqual([3]);
    expect(titleOf(folded([scan(9), scan(6), scan(4)])[0]!)).toBe("Scanned 3 cards");
    expect(detailOf(folded([scan(9), scan(4)])[0]!, "Main.json")).toBe("18:04 to 18:09");
    expect(titleOf(folded([scan(9, { cards: [card(1)] }), scan(4, { cards: [card(1)] })])[0]!)).toBe("Scanned 2 Card 1");
    const apart: HistoryEvent[][] = [
      [scan(40), scan(4)], [scan(9), scan(4, { undone: true })], [scan(9), scan(4, { source: "ui" })], [scan(9), scan(4, { collections: ["Other.json"] })],
      [scan(9, { kind: "bought" }), scan(4, { kind: "bought" })], [scan(9, { product: "Box" }), scan(4)], [scan(9, { actor: "Helper" }), scan(4)],
    ];
    expect(folded([deck(9, "Deleted deck main/Tide.ydk"), deck(8, "Saved deck main/Tide.ydk"), deck(7, "Saved deck main/Tide.ydk"), deck(6, "Created deck main/Tide.ydk")]).map(titleOf))
      .toEqual(["Deleted the deck Tide", "Changed the deck Tide 2 times", "Created the deck Tide"]);
    for (const events of apart) expect(folded(events)).toHaveLength(2);
  });

  it("joins small changes to one deck, whatever happened to others in between", () => {
    const other = event({ at: time(8), added: 1, cards: [card(1)] });
    expect(titles(deck(9, "Saved deck main/Tide.ydk"), other, deck(7, "Updated deck details of main/Tide.ydk"), deck(6, "Saved deck main/Tide.ydk"))).toEqual(["Changed the deck Tide 3 times", "Added Card 1"]);
    expect(titles(deck(9, "Saved deck main/Tide.ydk"), deck(8, "Brought back deck main/Tide.ydk"), deck(7, "Deleted deck main/Tide.ydk"), deck(6, "Saved deck main/Tide.ydk")))
      .toEqual(["Changed the deck Tide", "Brought back the deck Tide", "Deleted the deck Tide", "Changed the deck Tide"]);
    const folder = (minute: number, summary: string) => event({ at: time(minute), kind: "deck", folders: ["Shop"], summary });
    expect(titles(folder(9, "Updated folder style of Shop"), folder(8, "Created deck folder Shop"))).toEqual(["Created the folder Shop"]);
    expect(titles(folder(9, "Deleted deck folder Shop (move_to_main)"), folder(8, "Updated folder style of Shop"))).toEqual(["Deleted the folder Shop, its decks moved to the main folder", "Changed the folder Shop"]);
    const made = (minute: number, name: string) => event({ at: time(minute), kind: "deck", decks: [`main/${name}.ydk`], summary: `Created deck main/${name}.ydk (main +40/-0)` });
    expect(titles(made(9, "A"), made(8, "B"), made(7, "C"))).toEqual(["Created 3 decks"]);
    const box = (minute: number, name: string) => event({ at: time(minute), kind: "storage", summary: `Added storage ${name} in Main` });
    expect(titles(box(9, "A"), box(8, "B"))).toEqual(["Added 2 storages in Main"]);
    expect(titles(event({ at: time(9), kind: "collection", summary: "Created collection A" }))).toEqual(["Created collection A"]);
  });

  it("shows the cover cards of a deck, and one card of each of several", () => {
    expect(picturesOf([decked("A", [5, 6, 7])]).map(({ picture }) => picture)).toEqual([5, 6, 7]);
    expect(picturesOf([decked("A", [5, 6]), decked("B", [8, 9])]).map(({ picture, name }) => [picture, name])).toEqual([[5, "A"], [8, "B"]]);
  });

  it("starts a new day at midnight here", () => {
    const entries = folded([event({ at: new Date(2026, 11, 22, 0, 5).toISOString() }), event({ at: new Date(2026, 11, 21, 23, 58).toISOString() })]);
    expect(byDay(entries).map(({ day }) => day)).toEqual(["2026-12-22", "2026-12-21"]);
    const now = new Date(2026, 11, 22, 12);
    expect(dayWords(time(4), now)).toEqual({ name: "Today", date: "22 December" });
    expect(dayWords(time(4, 21), now).name).toBe("Yesterday");
    expect(dayWords(time(4, 18), now)).toEqual({ name: "Friday", date: "18 December" });
    expect(dayWords(new Date(2025, 11, 18).toISOString(), now).date).toBe("18 December 2025");
  });

  it("counts weeks from Monday, also across the change of the clocks", () => {
    const starts = weekStarts(new Date(2026, 11, 22, 12));
    expect(starts).toHaveLength(12);
    expect(starts.every((day) => day.getDay() === 1 && day.getHours() === 0)).toBe(true);
    expect([starts[0]!.getDate(), starts[11]!.getDate()]).toEqual([5, 21]);
    expect(weekStarts(new Date(2026, 11, 20, 12)).at(-1)!.getDate()).toBe(14); // a Sunday belongs to the week before
  });
});

const entry = (more: Partial<LogEntry>): LogEntry => ({ schema_version: 1, id: "1", timestamp: time(4), ...more });

describe("the full log", () => {
  it("shows what changed where one thing did", () => {
    const row = { card_id: 1, quantity: 2, condition: "Near Mint" };
    expect(changeWords(entry({ before: { cards: { a: row } }, after: { cards: { a: { ...row, quantity: 3 } } } }))).toBe("2 → 3");
    expect(changeWords(entry({ before: { cards: {} }, after: { cards: { a: row } } }))).toBe("0 → 2");
    expect(changeWords(entry({ before: { cards: { a: row } }, after: { cards: { a: { ...row, condition: "Played" } } } }))).toBe("Near Mint → Played");
    expect(changeWords(entry({ before: { status: "ok" }, after: { status: "not sent" } }))).toBe("ok → not sent");
    expect(changeWords(entry({ before: { a: 1, b: 1 }, after: { a: 2, b: 2 } }))).toBe("");
    expect(changeWords(entry({ before: null, after: { a: 1 } }))).toBe("");
  });

  it("names things as the pages do", () => {
    expect(whereOf(entry({ entity_type: "collection", entity_id: "Main.json" }))).toBe("Main");
    expect(whereOf(entry({ entity_type: "storage", entity_id: "Main.json/Box" }))).toBe("Main, Box");
    expect(whereOf(entry({ entity_type: "deck", entity_id: "main/Tide.ydk" }))).toBe("Deck Tide");
    expect(whereOf(entry({ entity_type: "something_new", entity_id: "x" }))).toBe("something new");
    expect(entryWords(entry({ entity_type: "collection", entity_id: "Main.json", summary: "Main: +1 Card" }))).toBe("+1 Card");
    const words = (summary: string) => entryWords(entry({ summary }));
    expect(words("Saved deck main/Tide.ydk (main +1/-0, side +2/-3)")).toBe("Saved deck Tide (Main Deck +1, Side Deck +2 −3)");
    expect(words("Moved deck Tide.ydk from Shop to main (folder deleted)")).toBe("Moved deck Tide from Shop to the main folder (folder deleted)");
    expect(words("Added storage main in Main")).toBe("Added storage main in Main");
  });

  it("writes before and after as lines", () => {
    expect(asLines({ status: "ok", cards: { a: { quantity: 1 } }, main: [1, 2], none: null, off: false, empty: {} })).toBe("status: ok\ncards:\n  a:\n    quantity: 1\nmain: 1, 2\nnone: nothing\noff: no\nempty: empty");
    expect(asLines(null)).toBe("nothing");
    expect(asLines([{ a: 1 }])).toBe("-\n  a: 1");
  });
});

const titleOfDeck = (kind: HistoryEvent["kind"], summary: string) => titleOf([event({ kind, summary, decks: ["main/Tide.ydk"] })]);
it("says what was undone, and names what came from an assistant", () => {
  expect(titleOfDeck("undo", "Undone: Deleted the deck Tide; Created deck main/Tide.ydk")).toBe("Undone: deleted the deck Tide");
  expect(titleOfDeck("undo", "Restored something")).toBe("Undone");
  expect(titleOfDeck("deck", "Created deck main/Tide (Main Deck +40); Made a deck of the proposed deck Tide")).toBe("Created the deck Tide from a proposal");
  expect(titleOfDeck("deck", "Applied a suggestion to deck main/Tide.ydk; Saved deck main/Tide.ydk")).toBe("Applied a suggestion to deck Tide");
});

it("names a change of a deck's ban list", () => {
  expect(plain("Updated the ban list of deck main/Tide.ydk")).toBe("Changed the ban list of Tide");
});
