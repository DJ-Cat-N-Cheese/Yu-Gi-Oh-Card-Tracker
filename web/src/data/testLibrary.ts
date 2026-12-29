import type { components } from "../api/schema";
import { buildLibrary, type Library, type Sources } from "./library";
import cases from "./setCodes.cases.json";

/** Small invented catalogs for the tests of the data layer. Not part of the app. */

type Schemas = components["schemas"];

export interface TestCard {
  id: number;
  name: string;
  type?: string;
  kind?: string;
  categories?: string[];
  race?: string;
  attribute?: string;
  archetype?: string;
  level?: number | null;
  arrows?: string[];
  attack?: number | null;
  defense?: number | null;
  images?: number[];
  printings?: TestPrinting[];
}
export interface TestPrinting {
  code: string;
  rarity: string;
  set?: string;
  image?: number;
  cents?: number;
  state?: "normal" | "low" | "offer_only" | "card";
}
export interface TestStack {
  id: number;
  code: string;
  rarity: string;
  image?: number | null;
  quantity?: number;
  condition?: string;
  language?: string;
  first?: boolean;
  storage?: string | null;
  position?: string;
  added?: string;
}

class Words {
  readonly list: string[];
  constructor(...known: string[]) {
    this.list = known;
  }
  number(word: string): number {
    const at = this.list.indexOf(word);
    return at >= 0 ? at : this.list.push(word) - 1;
  }
  orNull = (word: string | undefined): number | null => (word === undefined ? null : this.number(word));
}

const RARITIES: [string, string, string[]?, string?][] = [
  ["Prismatic Secret Rare", "PScR", [], "Prismatic Secret"],
  ["Secret Rare", "ScR"],
  ["Ultra Rare", "UR"],
  ["Super Rare", "SR"],
  ["Starfoil Rare", "SFR", ["Starfoil"], "Starfoil"],
  ["Rare", "R"],
  ["Common", "C"],
];

export const VOCABULARY: Schemas["Vocabulary"] = {
  version: "v",
  rarities: RARITIES.map(([label, short, aliases = [], badge = short]) => ({ id: label, label, short, badge, tiny: short, aliases })),
  conditions: [
    { id: "Near Mint", label: "Near Mint", short: "NM" },
    { id: "Played", label: "Played", short: "PL" },
  ],
  languages: [
    { id: "EN", label: "English" },
    { id: "DE", label: "German" },
    { id: "JP", label: "Japanese" },
  ],
  card_kinds: [
    { id: "monster", label: "Monster" },
    { id: "spell", label: "Spell" },
    { id: "trap", label: "Trap" },
    { id: "skill", label: "Skill card (Speed Duel)" },
    { id: "token", label: "Token" },
  ],
  monster_categories: ["Normal", "Effect", "Synchro", "Tuner"].map((id) => ({ id, label: id })),
  attributes: [{ id: "DARK", label: "Dark" }],
  spell_trap_types: [
    { id: "Continuous", label: "Continuous" },
    { id: "Counter", label: "Counter" },
  ],
  limited_editions: ["^LC\\d{2}-", "-(?:EN|DE)SE\\d+$"],
  regions: cases.regions,
};

export function testSources(
  cards: TestCard[],
  stacks: TestStack[] = [],
  days: Record<string, string> = {},
  storages: string[] = [],
): Omit<Sources, "prices"> & { prices: Schemas["CatalogPrices"] } {
  const types = new Words();
  const kinds: string[] = [];
  const [races, attributes, archetypes, rarities] = [new Words(), new Words(), new Words(), new Words()];
  const categorySets: string[][] = [];
  const sets: Schemas["CatalogSet"][] = [];
  const all = cards.flatMap((card, position) => (card.printings ?? []).map((printing) => ({ ...printing, position })));
  const setNumber = ({ code, set = "" }: TestPrinting) => {
    const prefix = code.split("-", 1)[0]!;
    const name = set || `Set ${prefix}`;
    const at = sets.findIndex((entry) => entry.code === prefix && entry.name === name);
    return at >= 0 ? at : sets.push({ code: prefix, name, released: days[prefix] ?? null, code_released: days[prefix] ?? null }) - 1;
  };
  const states = ["none", "normal", "low", "offer_only", "card"] as const;
  const [conditions, languages, stored, own] = [new Words("Near Mint", "Played"), new Words(), new Words(...storages), new Words()];
  return {
    vocabulary: VOCABULARY,
    cards: {
      version: "1",
      types: types.list,
      kinds,
      category_sets: categorySets,
      races: races.list,
      attributes: attributes.list,
      archetypes: archetypes.list,
      id: cards.map((card) => card.id),
      name: cards.map((card) => card.name),
      type: cards.map(({ type = "Effect Monster", kind = "monster" }) => {
        const number = types.number(`${type}/${kind}`);
        kinds[number] = kind;
        return number;
      }),
      categories: cards.map((card) => categorySets.push(card.categories ?? []) - 1),
      race: cards.map((card) => races.orNull(card.race)),
      attribute: cards.map((card) => attributes.orNull(card.attribute)),
      archetype: cards.map((card) => archetypes.orNull(card.archetype)),
      level: cards.map((card) => card.level ?? null),
      link: cards.map((card) => card.arrows?.length ?? null),
      arrow_sets: cards.map((card) => card.arrows ?? []),
      arrows: cards.map((card, position) => (card.arrows ? position : null)),
      scale: cards.map(() => null),
      attack: cards.map((card) => card.attack ?? null),
      defense: cards.map((card) => card.defense ?? null),
      images: cards.map((card) => card.images ?? [card.id]),
    },
    printings: {
      version: "1",
      sets,
      rarities: rarities.list,
      card: all.map((printing) => printing.position),
      set: all.map(setNumber),
      code: all.map((printing) => printing.code),
      rarity: all.map((printing) => rarities.number(printing.rarity)),
      image: all.map((printing) => printing.image ?? null),
    },
    prices: {
      version: "p",
      catalog: "1",
      currency: "EUR",
      states: [...states],
      dates: ["2026-12-20"],
      cents: all.map((printing) => printing.cents ?? null),
      state: all.map((printing) => states.indexOf(printing.cents === undefined ? ("none" as never) : (printing.state ?? "normal"))),
      low: all.map(() => null),
      high: all.map(() => null),
      date: all.map((printing) => (printing.cents === undefined ? null : 0)),
      unlisted: { card_id: [], code: [], rarity: [], cents: [], state: [], date: [] },
    },
    collection: {
      file: "Test.json",
      name: "Test",
      revision: "r",
      rarities: own.list,
      conditions: conditions.list,
      languages: languages.list,
      names: Object.fromEntries(stacks.map((stack) => [stack.id, `Own name ${stack.id}`])),
      entries: {
        card_id: stacks.map((stack) => stack.id),
        variant_id: stacks.map((stack) => `${stack.id}|${stack.code}|${stack.rarity}`),
        set_code: stacks.map((stack) => stack.code),
        rarity: stacks.map((stack) => own.number(stack.rarity)),
        image_id: stacks.map((stack) => stack.image ?? null),
        quantity: stacks.map((stack) => stack.quantity ?? 1),
        condition: stacks.map((stack) => conditions.number(stack.condition ?? "Near Mint")),
        language: stacks.map((stack) => languages.number(stack.language ?? "EN")),
        first_edition: stacks.map((stack) => stack.first ?? false),
        storage: stacks.map((stack) => stored.orNull(stack.storage ?? undefined)),
        position: stacks.map((stack) => stack.position ?? null),
        paid_cents: stacks.map(() => null),
        bought: stacks.map(() => null),
        added: stacks.map((stack) => stack.added ?? null),
      },
      storages: stored.list.map((name) => ({ name, type: "Box" })),
    },
  };
}

export const testLibrary = (...parts: Parameters<typeof testSources>): Library => buildLibrary(testSources(...parts));
