import type { ReactNode } from "react";

import { BoardArea, BoardCard } from "../../ui/dnd/Board";
import { CardBack, CardFace } from "./CardFace";
import {
  bottomOf, type Card, cardAt, countersOf, type Duel, nameOf, otherOf, type PileZone, pileOf, PILES, type Place, placeId, samePlace, type Side, strengthOf, type Zone,
} from "./duel";

/** What is being chosen: a free place, or a card. */
export type Choosing =
  | { card: Card; text: string; places: readonly Place[]; onPlace: (place: Place) => void }
  | { card: Card; text: string; cards: readonly string[]; onCard: (id: string) => void; direct?: () => void };

export interface MatProps {
  duel: Duel;
  selected: string | undefined;
  choosing: Choosing | undefined;
  onCard: (card: Card) => void;
  onPile: (player: Side, zone: PileZone, button: HTMLElement) => void;
  onLook: (card: Card | undefined) => void;
}

const areaId = (zone: Zone, slot: number | null, player: Side) => `${zone}|${slot ?? ""}|${player}`;
export function readArea(area: string): { zone: Zone; slot: number | null; player: Side } {
  const [zone, slot, player] = area.split("|") as [Zone, string, Side];
  return { zone, slot: slot === "" ? null : Number(slot), player };
}

const PLACE_NAMES = { MMZ: "monster zone", STZ: "spell and trap zone", EMZ: "Extra monster zone", FIELD_ZONE: "field zone" } as const;
export function areaName(area: string, bottom: Side): string {
  const { zone, slot, player } = readArea(area);
  const whose = player === bottom ? "your" : "the other";
  if (zone === "HAND") return `${whose} hand`;
  const pile = PILES.find(({ value }) => value === zone);
  if (pile) return `${whose} ${pile.name}`;
  return zone === "EMZ" ? `extra monster zone ${slot! + 1}` : `${whose} ${PLACE_NAMES[zone as Place["zone"]]}${slot === null ? "" : ` ${slot + 1}`}`;
}

/** Seven places wide, five high, the own side below. */
export function Mat({ onPile, ...props }: MatProps) {
  const { duel } = props;
  const bottom = bottomOf(duel);
  const top = otherOf(bottom);
  const places = (zone: Place["zone"], player: Side) => {
    const slots = [0, 1, 2, 3, 4].map((slot) => <Slot key={slot} {...props} place={{ zone, slot, player }} whose={player === bottom ? "Your" : "Other"} />);
    return player === bottom ? slots : slots.toReversed();
  };
  const field = (player: Side) => <Slot {...props} place={{ zone: "FIELD_ZONE", slot: null, player }} whose={player === bottom ? "Your" : "Other"} />;
  const extra = (slot: number) => <Slot {...props} place={{ zone: "EMZ", slot, player: null }} whose="" />;
  const pile = (player: Side, zone: PileZone) => <PileSlot duel={duel} player={player} zone={zone} whose={player === bottom ? "your" : "the other"} onPile={onPile} />;
  const left = bottom === "p1" ? 0 : 1;
  return (
    <div className="playtest-mat" role="group" aria-label="Board">
      {pile(top, "MAIN_DECK")}{places("STZ", top)}{pile(top, "EXTRA_DECK")}
      {pile(top, "GY")}{places("MMZ", top)}{field(top)}
      {pile(top, "BANISHED")}<span />{extra(left)}<span />{extra(1 - left)}<span />{pile(bottom, "BANISHED")}
      {field(bottom)}{places("MMZ", bottom)}{pile(bottom, "GY")}
      {pile(bottom, "EXTRA_DECK")}{places("STZ", bottom)}{pile(bottom, "MAIN_DECK")}
    </div>
  );
}

function Slot({ duel, place, whose, choosing, ...rest }: Omit<MatProps, "onPile"> & { place: Place; whose: string }) {
  const card = cardAt(duel, place);
  const free = choosing && "places" in choosing && choosing.places.some((one) => samePlace(one, place)) ? choosing : undefined;
  const label = `${whose} ${PLACE_NAMES[place.zone]}${place.slot === null ? "" : ` ${place.slot + 1}`}`.trim();
  return (
    <BoardArea as="div" area={areaId(place.zone, place.slot, place.player ?? bottomOf(duel))} className="playtest-slot" role="group" aria-label={label}>
      {card ? <CardOnBoard card={card} area={placeId(place)} choosing={choosing} {...rest} />
        : !free && (place.zone === "FIELD_ZONE" || place.zone === "EMZ") && <span className="playtest-slot-name" aria-hidden="true">{place.zone === "EMZ" ? "Extra zone" : "Field"}</span>}
      {free && <button type="button" className="playtest-free" aria-label={`Put it in ${label.toLowerCase()}`} onClick={() => free.onPlace(place)}>{place.slot === null ? "Here" : place.slot + 1}</button>}
    </BoardArea>
  );
}

function PileSlot({ duel, player, zone, whose, onPile }: { duel: Duel; player: Side; zone: PileZone; whose: string; onPile: MatProps["onPile"] }) {
  const cards = pileOf(duel[player], zone);
  const { label, name } = PILES.find(({ value }) => value === zone)!;
  const [first] = cards;
  const open = zone === "GY" || zone === "BANISHED";
  return (
    <BoardArea as="div" area={areaId(zone, null, player)} className="playtest-slot">
      <button type="button" className="playtest-pile" aria-label={`${label} ${cards.length}, ${whose} ${name}`} onClick={(event) => onPile(player, zone, event.currentTarget)}>
        {first && (open ? <CardFace card={first} /> : <CardBack />)}
        <span className="playtest-pile-name">{label} {cards.length}</span>
      </button>
    </BoardArea>
  );
}

export function Hand({ duel, player, small = false, label, ...rest }: Omit<MatProps, "onPile"> & { player: Side; small?: boolean; label: string }) {
  const cards = duel[player].hand;
  return (
    <BoardArea as="div" area={areaId("HAND", null, player)} className={small ? "playtest-hand playtest-hand--small" : "playtest-hand"} role="group" aria-label={label}>
      {cards.map((card) => <CardOnBoard key={card.id} card={card} area={undefined} {...rest} />)}
      {cards.length === 0 && <span className="playtest-slot-name">No cards in hand</span>}
    </BoardArea>
  );
}

type CardOnBoardProps = Pick<MatProps, "selected" | "choosing" | "onCard" | "onLook"> & { card: Card; area: string | undefined };

function CardOnBoard({ card, selected, choosing, onCard, onLook }: CardOnBoardProps) {
  const target = choosing && "cards" in choosing && choosing.cards.includes(card.id) ? choosing : undefined;
  const counters = countersOf(card);
  const name = nameOf(card);
  const words = [
    name, card.name !== null && card.face_down && "face-down", card.defense_position && "in defence", !card.face_down && strengthOf(card),
    counters > 0 && `${counters} ${counters === 1 ? "counter" : "counters"}`, card.materials.length > 0 && `${card.materials.length} material below`,
  ].filter(Boolean).join(", ");
  const classes = ["playtest-card", card.defense_position && "playtest-card--defence", selected === card.id && "playtest-card--selected", target && "playtest-card--target"].filter(Boolean).join(" ");
  const badges: ReactNode = (
    <>
      {counters > 0 && <span className="playtest-badge" aria-hidden="true" data-tip="Counters">{counters}</span>}
      {card.materials.length > 0 && <span className="playtest-badge playtest-badge--below" aria-hidden="true" data-tip="Materials">{card.materials.length}</span>}
    </>
  );
  return (
    <BoardCard as="div" id={card.id} name={name} picture={<span className="playtest-lifted" style={{ width: 70 }}><CardFace card={card} /></span>} className={classes}>
      {(lift) => (
        <button
          type="button"
          {...lift}
          aria-label={target ? `Choose ${words}` : words}
          aria-pressed={selected === card.id}
          onClick={() => (target ? target.onCard(card.id) : onCard(card))}
          onPointerEnter={(event) => event.pointerType === "mouse" && onLook(card)}
          onPointerLeave={() => onLook(undefined)}
        >
          <CardFace card={card} />
          {badges}
        </button>
      )}
    </BoardCard>
  );
}
