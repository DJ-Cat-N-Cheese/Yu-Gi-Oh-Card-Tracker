import { type Action, type BoardSide, type Card, cardAt, type Duel, findCard, otherOf, PHASES, type Side, type Verb } from "./duel";

type Placed = Pick<Card, "face_down" | "defense_position">;
const UP: Placed = { face_down: false, defense_position: false };
const PLACED: Partial<Record<Verb, Placed>> = {
  normal_summon: UP, special_summon_atk: UP, activate: UP,
  special_summon_def: { face_down: false, defense_position: true },
  set_monster: { face_down: true, defense_position: true },
  set_st: { face_down: true, defense_position: false },
};
interface Pile {
  zone: Card["zone"];
  pile: "hand" | "grave" | "banished" | "deck" | "extra";
  last?: boolean;
  face_down?: boolean;
}
const LEAVES: Partial<Record<Verb, Pile>> = {
  to_hand: { zone: "HAND", pile: "hand", last: true },
  to_gy: { zone: "GY", pile: "grave" },
  banish: { zone: "BANISHED", pile: "banished" },
  banish_fd: { zone: "BANISHED", pile: "banished", face_down: true },
  deck_top: { zone: "MAIN_DECK", pile: "deck" },
  deck_bottom: { zone: "MAIN_DECK", pile: "deck", last: true },
  to_extra: { zone: "EXTRA_DECK", pile: "extra" },
};

/**
 * The board as it will be after an action, for showing it before the answer. Undefined where that is not certain (a
 * shuffle, a coin, a card with materials) or where the action is not possible; then the board waits for the server.
 * `expect.cases.json` holds what the server really does, and the tests of both sides read it.
 */
export function expected(before: Duel, action: Action): Duel | undefined {
  const duel = structuredClone(before);
  if (!change(duel, action)) return undefined;
  duel.can_undo = true;
  duel.can_redo = false;
  return duel;
}

function change(duel: Duel, action: Action): boolean {
  switch (action.action) {
    case "adjust_lp": {
      const side = duel[action.player];
      const { mode = "delta", amount = 0 } = action;
      side.lp = mode === "halve" ? Math.ceil(side.lp / 2) : Math.max(0, mode === "set" ? amount : side.lp + amount);
      return true;
    }
    case "set_phase":
      duel.phase = action.phase;
      return true;
    case "next_phase": {
      const next = PHASES[PHASES.findIndex(({ value }) => value === duel.phase) + 1];
      if (!next) return nextTurn(duel);
      duel.phase = next.value;
      return true;
    }
    case "next_turn":
      return nextTurn(duel);
    case "draw": {
      const side = duel[action.player];
      const drawn = side.deck.splice(0, action.count ?? 1);
      if (drawn.length === 0 || drawn.some(({ kind }) => kind === "hidden") || duel.revealed) return false;
      side.hand.push(...drawn.map((card) => ({ ...card, zone: "HAND" as const })));
      return true;
    }
    case "adjust_counters": {
      const card = findCard(duel, action.card);
      if (!card) return false;
      const { by = 1, kind = "generic" } = action;
      const count = Math.max(0, (card.counters[kind] ?? 0) + by);
      if (count > 0) card.counters[kind] = count;
      else delete card.counters[kind];
      return true;
    }
    case "play":
      return play(duel, action);
    case "move":
      return move(duel, action);
    default:
      return false;
  }
}

function nextTurn(duel: Duel): boolean {
  duel.turn += 1;
  duel.active = otherOf(duel.active);
  duel.phase = "DP";
  return true;
}

function play(duel: Duel, { card: id, verb, zone, slot, player }: Extract<Action, { action: "play" }>): boolean {
  const card = findCard(duel, id);
  // What a hidden card is becomes known only from the server.
  if (!card || card.kind === "hidden" || (duel.view !== "both" && card.controller !== duel.view)) return false;
  const lies = card.zone === "MMZ" || card.zone === "EMZ" || card.zone === "STZ" || card.zone === "FIELD_ZONE";
  if (verb === "change_position") {
    if (card.face_down) return false;
    card.defense_position = !card.defense_position;
    return true;
  }
  if (verb === "flip_summon" || verb === "flip_face_up") {
    card.face_down = false;
    if (verb === "flip_summon") card.defense_position = false;
    return true;
  }
  if (verb === "flip_face_down") {
    card.face_down = true;
    card.defense_position = card.zone === "MMZ" || card.zone === "EMZ";
    return true;
  }
  const leaves = LEAVES[verb];
  if (leaves) return lay(duel, card, leaves, card.owner);
  const placed = verb === "move_zone" && lies ? card : PLACED[verb];
  return placed !== undefined && put(duel, card, zone, slot ?? null, player ?? card.controller, placed);
}

/** Dragged. On the field it stays as it lies, from elsewhere it comes face-up in attack. */
function move(duel: Duel, { card: id, zone, slot, player }: Extract<Action, { action: "move" }>): boolean {
  const card = findCard(duel, id);
  if (!card || card.kind === "hidden" || !player || (duel.view !== "both" && player !== duel.view && zone !== "EMZ")) return false;
  const pile = Object.values(LEAVES).find((one) => one.zone === zone);
  if (pile) return lay(duel, card, { ...pile, last: zone === "HAND" }, player);
  const [from, to] = [card.zone, zone].map((one) => (one === "MMZ" || one === "EMZ" ? "monster" : one === "STZ" || one === "FIELD_ZONE" ? "spell" : undefined));
  if (from && from !== to) return false;
  return put(duel, card, zone, slot ?? null, zone === "EMZ" ? card.controller : player, from ? card : UP);
}

function lay(duel: Duel, card: Card, { zone, pile, last, face_down = false }: Pile, player: Side): boolean {
  if (card.zone === "XYZ_MATERIAL" || duel.revealed || card.materials.length > 0) return false;
  if (duel.view !== "both" && player !== duel.view && (face_down || pile === "hand" || pile === "deck" || pile === "extra")) return false; // not seen any more
  remove(duel, card.id);
  if (card.kind === "token") return true;
  const moved: Card = { ...card, zone, slot: null, controller: player, counters: {}, face_down, defense_position: false };
  if (last) duel[player][pile].push(moved);
  else duel[player][pile].unshift(moved);
  return true;
}

function put(duel: Duel, card: Card, zone: Card["zone"] | null | undefined, slot: number | null, player: Side, { face_down, defense_position }: Placed): boolean {
  if (card.zone === "XYZ_MATERIAL" || duel.revealed) return false;
  if (duel.view !== "both" && player !== duel.view && face_down) return false; // not seen any more
  if (zone !== "MMZ" && zone !== "EMZ" && zone !== "STZ" && zone !== "FIELD_ZONE") return false;
  if ((zone !== "FIELD_ZONE" && slot === null) || cardAt(duel, { zone, slot, player })) return false;
  remove(duel, card.id);
  const moved: Card = { ...card, zone, slot, controller: player, face_down, defense_position };
  if (zone === "EMZ") duel.extra_zones[slot!] = moved;
  else if (zone === "FIELD_ZONE") duel[player].field = moved;
  else duel[player][zone === "MMZ" ? "monsters" : "spells"][slot!] = moved;
  return true;
}

function remove(duel: Duel, id: string): void {
  const without = (places: (Card | null)[]) => places.map((card) => (card?.id === id ? null : card));
  duel.extra_zones = without(duel.extra_zones);
  for (const player of ["p1", "p2"] satisfies Side[]) {
    const side: BoardSide = duel[player];
    side.monsters = without(side.monsters);
    side.spells = without(side.spells);
    if (side.field?.id === id) side.field = null;
    for (const pile of ["hand", "deck", "extra", "grave", "banished"] as const) side[pile] = side[pile].filter((card) => card.id !== id);
  }
}

/** Said right after a coin or a die, as nothing on the board changes. */
export const fell = (duel: Duel, action: Action): string | undefined =>
  action.action === "flip_coin" ? (duel.coin === "HEADS" ? "Heads" : "Tails") : action.action === "roll_die" ? `The die shows ${duel.die}` : undefined;
