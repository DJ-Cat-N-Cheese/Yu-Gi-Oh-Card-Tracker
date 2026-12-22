import { type Action, type Card, cardAt, countersOf, type Duel, otherOf, type Place, type Side, sideOf, type Verb } from "./duel";

/** What can be done with a card. `places`: somebody chooses one of the free ones first. */
export interface CardAction {
  label: string;
  /** Said while a place is chosen, after the name of the card. */
  how?: string;
  do?: Action;
  verb?: Verb;
  zones?: readonly Place["zone"][];
  /** Only the two outer places. */
  scales?: boolean;
  choose?: "attack" | "attach";
}

const MONSTER = ["MMZ", "EMZ"] as const;
const SPECIAL: CardAction[] = [
  { label: "Special summon, attack", how: "special summon in attack", verb: "special_summon_atk", zones: MONSTER },
  { label: "Special summon, defence", how: "special summon in defence", verb: "special_summon_def", zones: MONSTER },
];
const SCALE: CardAction = { label: "Activate as pendulum scale", how: "activate as pendulum scale", verb: "activate", zones: ["STZ"], scales: true };

/** Everything that is possible with this card where it lies, the most likely first. */
export function cardActions(card: Card): CardAction[] {
  const play = (label: string, verb: Verb): CardAction => ({ label, do: { action: "play", card: card.id, verb } });
  const counter = (label: string, by: number): CardAction => ({ label, do: { action: "adjust_counters", card: card.id, by, kind: "generic" } });
  const { zone, kind } = card;
  const extra = kind === "extra_monster";
  const monster = extra || kind === "monster" || kind === "token" || kind === "hidden";
  const spell = kind === "spell" || kind === "field_spell";
  const toZone = [kind === "field_spell" ? "FIELD_ZONE" : "STZ"] as const;
  const activate: CardAction = { label: "Activate", how: "activate", verb: "activate", zones: toZone };
  const setSpell: CardAction = { label: "Set", how: "set", verb: "set_st", zones: toZone };
  const grave = play("To the graveyard", "to_gy");
  const banish = [play("Banish", "banish"), play("Banish face-down", "banish_fd")];
  const deck = [play("Top of the deck", "deck_top"), play("Bottom of the deck", "deck_bottom")];
  const counters = [counter("Add counter", 1), ...(countersOf(card) > 0 ? [counter("Remove counter", -1)] : [])];

  if (zone === "XYZ_MATERIAL") {
    const detach = (label: string, to: "GY" | "HAND" | "BANISHED"): CardAction => ({ label, do: { action: "detach_material", card: card.id, zone: to } });
    return [detach("Detach to the graveyard", "GY"), detach("Detach to the hand", "HAND"), detach("Detach and banish", "BANISHED")];
  }
  if (zone === "HAND") {
    return [
      ...(monster && kind !== "hidden" ? [
        { label: "Normal summon", how: "normal summon", verb: "normal_summon", zones: ["MMZ"] } as const,
        { label: "Set", how: "set", verb: "set_monster", zones: ["MMZ"] } as const,
        ...SPECIAL,
        card.pendulum ? SCALE : play("Activate", "activate"),
      ] : []),
      ...(spell ? [activate, setSpell] : kind === "trap" ? [setSpell, activate] : []),
      grave, ...banish, ...deck, ...(extra ? [play("To the Extra Deck", "to_extra")] : []),
    ];
  }
  if (zone === "MMZ" || zone === "EMZ") {
    const material = card.materials.at(-1);
    const more: CardAction[] = [
      ...(card.face_down ? [play("Flip face-up, defence", "flip_face_up")] : [play(card.defense_position ? "To attack" : "To defence", "change_position"), play("Set face-down", "flip_face_down")]),
      { label: "Move to another zone", how: "move", verb: "move_zone", zones: MONSTER },
      ...(kind === "token" ? [] : [{ label: "Attach as Xyz material", choose: "attach" } as const]),
      ...(material ? [{ label: "Detach 1 material", do: { action: "detach_material", card: material.id, zone: "GY" } } as const] : []),
      ...counters,
    ];
    const first: CardAction = card.face_down ? play("Flip summon", "flip_summon") : { label: "Attack", choose: "attack" };
    if (kind === "token") return [first, { label: "Remove token", do: { action: "remove_token", card: card.id } }, ...more];
    return [first, grave, ...more, ...banish, play("Back to the hand", "to_hand"), ...(extra ? [play("Back to the Extra Deck", "to_extra")] : []), ...deck];
  }
  if (zone === "STZ" || zone === "FIELD_ZONE") {
    return [
      ...(card.face_down ? [play("Activate", "activate")] : []), grave,
      ...(card.pendulum && !card.face_down ? SPECIAL : []),
      ...(card.face_down ? [] : [play("Set face-down", "flip_face_down")]),
      ...(zone === "STZ" ? [{ label: "Move to another zone", how: "move", verb: "move_zone", zones: ["STZ"] } as const] : []),
      ...counters, ...banish, play("Back to the hand", "to_hand"), ...deck, ...(extra ? [play("Back to the Extra Deck", "to_extra")] : []),
    ];
  }
  const inExtra = zone === "EXTRA_DECK";
  return [
    ...(inExtra ? [] : [play("To the hand", "to_hand")]),
    ...(monster && kind !== "hidden" ? [...SPECIAL, ...(inExtra ? [] : [{ label: "Set monster", how: "set", verb: "set_monster", zones: ["MMZ"] } as const])] : []),
    ...(spell || kind === "trap" ? [activate, setSpell] : []),
    ...(card.pendulum && inExtra ? [SCALE] : []),
    ...(monster && kind !== "token" && kind !== "hidden" ? [{ label: "Attach as Xyz material", choose: "attach" } as const] : []),
    ...(zone === "GY" ? [] : [grave]),
    ...(zone === "BANISHED" ? (card.face_down ? [] : banish.slice(1)) : banish),
    ...(extra ? (inExtra ? [] : [play("Back to the Extra Deck", "to_extra")]) : deck),
  ];
}

const PLACES: Record<Place["zone"], readonly (number | null)[]> = { MMZ: [0, 1, 2, 3, 4], STZ: [0, 1, 2, 3, 4], EMZ: [0, 1], FIELD_ZONE: [null] };

/** Where the card can go now. A field spell takes the place of the one that lies there. */
export function freePlaces(duel: Duel, card: Card, action: CardAction): Place[] {
  const player = sideOf(card);
  return (action.zones ?? [])
    .flatMap((zone) => PLACES[zone].map((slot): Place => ({ zone, slot, player: zone === "EMZ" ? null : player })))
    .filter((place) => (place.zone === "FIELD_ZONE" || cardAt(duel, place) === null) && (!action.scales || place.slot === 0 || place.slot === 4));
}

export const playedTo = (card: Card, verb: Verb, { zone, slot, player }: Place): Action => ({ action: "play", card: card.id, verb, zone, slot, player: player ?? sideOf(card) });

const monstersOf = (duel: Duel, side: Side): Card[] => [...duel[side].monsters, ...duel.extra_zones.filter((card) => card?.controller === side)].filter((card) => card !== null);
/** The cards that can be tapped to say what is attacked, or what the card is attached to. */
export function targets(duel: Duel, card: Card, choose: "attack" | "attach"): Card[] {
  if (choose === "attack") return monstersOf(duel, otherOf(card.controller));
  return [...monstersOf(duel, "p1"), ...monstersOf(duel, "p2")].filter((one) => one.id !== card.id && one.kind !== "token");
}

/** What can be done with a deck without opening it. */
export const deckActions = (player: Side, top: Card | undefined): { label: string; do: Action }[] => [
  { label: "Draw", do: { action: "draw", player, count: 1 } },
  { label: "Shuffle", do: { action: "shuffle", player } },
  ...(top ? [
    { label: "Top card to the graveyard", do: { action: "mill", player, count: 1 } },
    { label: "Banish top card", do: { action: "play", card: top.id, verb: "banish" } },
    { label: "Banish top card face-down", do: { action: "play", card: top.id, verb: "banish_fd" } },
  ] as const : []),
];
