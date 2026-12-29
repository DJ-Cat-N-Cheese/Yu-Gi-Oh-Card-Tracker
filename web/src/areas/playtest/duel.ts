import type { components } from "../../api/schema";

type Schemas = components["schemas"];
export type Duel = Schemas["Duel"];
export type Card = Schemas["BoardCard"];
export type BoardSide = Schemas["BoardSide"];
export type Setup = Schemas["DuelSetup"];
export type Action = Schemas["DuelActionRequest"]["do"];
export type Verb = Schemas["Play"]["verb"];
export type Side = "p1" | "p2";
export type View = Duel["view"];
export type Phase = Duel["phase"];
export type Zone = Schemas["Move"]["zone"];
export type PileZone = "MAIN_DECK" | "EXTRA_DECK" | "GY" | "BANISHED";

export const PHASES: readonly { value: Phase; label: string; name: string }[] = [
  { value: "DP", label: "Draw", name: "Draw phase" },
  { value: "SP", label: "Standby", name: "Standby phase" },
  { value: "MP1", label: "Main 1", name: "Main phase 1" },
  { value: "BP", label: "Battle", name: "Battle phase" },
  { value: "MP2", label: "Main 2", name: "Main phase 2" },
  { value: "EP", label: "End", name: "End phase" },
];
export const PILES: readonly { value: PileZone; label: string; name: string }[] = [
  { value: "MAIN_DECK", label: "Deck", name: "Deck" },
  { value: "EXTRA_DECK", label: "Extra", name: "Extra Deck" },
  { value: "GY", label: "Grave", name: "Graveyard" },
  { value: "BANISHED", label: "Banished", name: "Banished cards" },
];

/** Turned around for player 2. */
export const bottomOf = (duel: Duel): Side => (duel.view === "p2" ? "p2" : "p1");
export const otherOf = (side: Side): Side => (side === "p1" ? "p2" : "p1");
export const pileOf = (side: BoardSide, zone: PileZone): Card[] =>
  zone === "MAIN_DECK" ? side.deck : zone === "EXTRA_DECK" ? side.extra : zone === "GY" ? side.grave : side.banished;

export interface Place {
  zone: "MMZ" | "EMZ" | "STZ" | "FIELD_ZONE";
  slot: number | null;
  /** Whose it is; the extra monster zones belong to nobody. */
  player: Side | null;
}
export const placeId = ({ zone, slot, player }: Place): string => `${zone}:${slot ?? ""}:${player ?? ""}`;
export const samePlace = (a: Place, b: Place): boolean => placeId(a) === placeId(b);

export function cardAt(duel: Duel, { zone, slot, player }: Place): Card | null {
  if (zone === "EMZ") return duel.extra_zones[slot!] ?? null;
  const side = duel[player!];
  return zone === "FIELD_ZONE" ? side.field : ((zone === "MMZ" ? side.monsters : side.spells)[slot!] ?? null);
}

export function allCards(duel: Duel): Card[] {
  const sides = [duel.p1, duel.p2].flatMap((side) => [...side.hand, ...side.monsters, ...side.spells, side.field, ...side.deck, ...side.extra, ...side.grave, ...side.banished]);
  const cards = [...duel.extra_zones, ...sides].filter((card) => card !== null);
  return [...cards, ...cards.flatMap((card) => card.materials)];
}
export const findCard = (duel: Duel, id: string): Card | undefined => allCards(duel).find((card) => card.id === id);

const onField = (card: Card) => card.zone === "MMZ" || card.zone === "EMZ" || card.zone === "STZ" || card.zone === "FIELD_ZONE";
/** Who plays the card: on the field its controller, elsewhere the side it lies on. */
export const sideOf = (card: Card): Side => (onField(card) || card.zone === "HAND" ? card.controller : card.owner);

export const nameOf = (card: Card): string => card.name ?? (card.zone === "HAND" ? "Hidden card" : "Face-down card");
export const strengthOf = (card: Card): string => [card.atk === null ? "" : `ATK ${strength(card.atk)}`, card.defense === null ? "" : `DEF ${strength(card.defense)}`].filter(Boolean).join(", ");
const strength = (value: number) => (value < 0 ? "?" : value);
export const countersOf = (card: Card): number => Object.values(card.counters).reduce((sum, count) => sum + count, 0);

/** The log calls the sides P1 and P2. */
export const readable = (text: string): string => text.replace(/\bP([12])\b/g, "Player $1").replace(/\b(?:the )?GY\b/g, "the graveyard").replace(/\bin DEF\b/g, "in defence").replace(/\bin ATK\b/g, "in attack");
