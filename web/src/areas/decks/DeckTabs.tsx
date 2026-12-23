import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { messageOf } from "../../api/errors";
import { cardAddress, cardPicture, storageAddress } from "../../data/addresses";
import { Button, ButtonLink } from "../../ui/Button";
import { CheckBox } from "../../ui/Field";
import { Icon } from "../../ui/Icon";
import { LoadingRows } from "../../ui/Loading";
import { Empty } from "../../ui/Page";
import { Link } from "../../ui/Link";
import { List, Row, Thumb } from "../../ui/Row";
import { cardsCounted, type Place, pullListQuery, type Summary } from "./data";
import type { Look } from "./deck";
import { hinted } from "./cardFacts";
import { CardPicture } from "./DeckBoard";
import { Kinds } from "./DeckRow";
import { eachText } from "./rules";
import { drawOne, inHand, leftInDeck, mulligan, newHand, type TestHand } from "./testHand";

const percent = (chance: number | null | undefined) => (chance === null || chance === undefined ? "-" : `${(chance * 100).toFixed(1)} %`);

export function TestHandTab({ main, hand, onHand, look, summary }: { main: readonly number[]; hand: TestHand | undefined; onHand: (hand: TestHand) => void; look: Look; summary: Summary | undefined }) {
  if (main.length === 0) return <Empty icon="cards" title="No cards to draw">Put cards into the Main Deck first.</Empty>;
  const chances = summary?.opening_hand;
  const handTraps = new Set(summary?.hand_traps.cards.map((card) => card.card_id));
  const isHandTrap = (passcode: number) => handTraps.has(look(passcode)?.id ?? passcode);
  return (
    <div className="decks-hand">
      <div className="decks-hand-do">
        <Button look={hand ? undefined : "main"} onClick={() => onHand(newHand(main))}>{hand ? "New hand" : "Draw a hand"}</Button>
        {hand && <Button disabled={leftInDeck(hand) === 0} onClick={() => onHand(drawOne(hand))}>Draw one</Button>}
        {hand && <Button onClick={() => onHand(mulligan(hand, main))}>Mulligan</Button>}
      </div>
      {hand ? (
        <>
          <ul className="decks-hand-cards" aria-label="Hand">
            {inHand(hand).map((passcode, at) => {
              const card = look(passcode);
              const name = card?.name ?? `Card ${passcode}`;
              return (
                <li key={`${hand.seed} ${at}`}>
                  <Link to={cardAddress(card?.id ?? passcode)} aria-label={name} {...hinted(passcode, name)}><CardPicture passcode={passcode} name={name} /></Link>
                  <small>{card?.kind ?? "unknown"}{isHandTrap(passcode) && <span className="decks-hand-trap">, hand trap</span>}</small>
                </li>
              );
            })}
          </ul>
          <p className="small decks-hand-state" role="status">
            {hand.drawn} of {hand.order.length} drawn. {hand.mulligans > 0 && `${hand.mulligans} ${hand.mulligans === 1 ? "mulligan" : "mulligans"}. `}Shuffle number {hand.seed}.
          </p>
        </>
      ) : <p className="small">Five cards from the Main Deck, shuffled anew each time.</p>}
      {hand && <Drawn cards={inHand(hand)} look={look} handTraps={summary && inHand(hand).filter(isHandTrap)} />}
      {chances && (
        <section aria-label="Chances">
          <h2>In the first {chances.cards} cards</h2>
          <dl className="decks-chances">
            <div><dt>At least 1 monster</dt><dd>{percent(chances.monster)}</dd></div>
            <div><dt>At least 1 spell or trap</dt><dd>{percent(chances.spell_or_trap)}</dd></div>
            <div><dt>At least 1 hand trap</dt><dd>{percent(chances.hand_trap)}</dd></div>
          </dl>
        </section>
      )}
    </div>
  );
}

const countOf = (count: number, one: string) => <span className={count === 0 ? "decks-drawn--none" : undefined}><b>{count}</b> {one}{count !== 1 && "s"}</span>;

/** What the hand is made of. Hand traps are monsters or traps as well, so they stand apart. */
function Drawn({ cards, look, handTraps }: { cards: readonly number[]; look: Look; handTraps: readonly number[] | undefined }) {
  const kinds = cards.map((passcode) => look(passcode)?.kind);
  const names = [...new Set(handTraps?.map((passcode) => look(passcode)?.name))].join(", ");
  return (
    <p className="decks-drawn" role="group" aria-label="This hand">
      <span>This hand:</span>
      {countOf(kinds.filter((kind) => kind === "monster").length, "monster")}
      {countOf(kinds.filter((kind) => kind === "spell").length, "spell")}
      {countOf(kinds.filter((kind) => kind === "trap").length, "trap")}
      {handTraps && <span className="decks-drawn-traps" data-tip={names || undefined}>{countOf(handTraps.length, "hand trap")}{names && <span className="sr">: {names}</span>}</span>}
    </p>
  );
}

const PRINT = "M7 8V4h10v4M7 17H4V8h16v9h-3M7 14h10v6H7z";

/** A storage of the collection the list counts from, which need not be the open one. */
function pullAddress(collection: string, storage: string, position?: string | null): string {
  const [path, query] = storageAddress(storage, position).split("?");
  const params = new URLSearchParams(query);
  params.set("open", collection);
  return `${path}?${params}`;
}

/** What is pulled already. Kept as long as the browser tab is open, also over another tab of the deck and a reload. */
function usePulled(list: string): [ReadonlySet<string>, (key: string, on: boolean) => void] {
  const name = `openyugi-pulled ${list}`;
  const [ticked, setTicked] = useState(() => ({ name, keys: pulledOf(name) }));
  if (ticked.name !== name) setTicked({ name, keys: pulledOf(name) });
  const tick = (key: string, on: boolean) => {
    const keys = new Set(ticked.keys);
    if (on) keys.add(key);
    else keys.delete(key);
    setTicked({ name, keys });
    try {
      sessionStorage.setItem(name, JSON.stringify([...keys]));
    } catch {} // the browser keeps nothing
  };
  return [ticked.keys, tick];
}
function pulledOf(name: string): ReadonlySet<string> {
  try {
    const keys: unknown = JSON.parse(sessionStorage.getItem(name) ?? "[]");
    return new Set(Array.isArray(keys) ? keys.map(String) : []);
  } catch {
    return new Set();
  }
}

export function PullListTab({ deck, collection, saving }: { deck: Place; collection: string | undefined; saving: boolean }) {
  const { data, error, refetch } = useQuery({ ...pullListQuery(deck, collection ?? ""), enabled: collection !== undefined && !saving });
  const [ticked, tick] = usePulled(`${deck.folder}/${deck.filename} ${collection ?? ""}`);
  if (!collection) return <Empty icon="storage" title="No collection to pull from">Choose one with “Count cards from”.</Empty>;
  if (error && !data) return <Empty icon="warning" title="The pull list could not be loaded" action={<Button look="main" onClick={() => void refetch()}>Try again</Button>}>{messageOf(error)}</Empty>;
  if (!data) return <LoadingRows label="Loading the pull list" />;
  return (
    <div className="decks-pull">
      <div className="decks-pull-head">
        <p>{data.total_cards_owned} of {cardsCounted(data.total_cards_needed)} are yours{data.total_cards_missing > 0 ? `, ${data.total_cards_missing} missing` : ""}.</p>
        <Button small onClick={() => window.print()}><Icon name={PRINT} />Print</Button>
      </div>
      {data.groups.map((group) => (
        <section key={group.storage_location ?? ""} aria-label={group.storage_location ?? "No storage"}>
          <h2>
            {group.storage_location ?? "No storage"} <span>{group.total_cards}</span>
            {group.storage_location && <ButtonLink look="quiet" small to={pullAddress(collection, group.storage_location)}>Open</ButtonLink>}
          </h2>
          <List label={`From ${group.storage_location ?? "no storage"}`}>
            {group.entries.map((entry) => {
              const key = [group.storage_location, entry.card_id, entry.set_code, entry.rarity, entry.language, entry.condition, entry.first_edition, entry.storage_position].join("|");
              return (
                <Row
                  key={key}
                  before={<Thumb picture={cardPicture(entry.card_id)} />}
                  title={`${entry.quantity_to_pull}× ${entry.card_name}`}
                  detail={[entry.set_code, entry.rarity, entry.language, entry.condition, entry.first_edition ? "1st edition" : ""].filter(Boolean).join(", ")}
                  state={ticked.has(key) ? "marked" : undefined}
                  actions={
                    <>
                      {group.storage_location && entry.storage_position && (
                        <span className="decks-spot"><ButtonLink look="quiet" small to={pullAddress(collection, group.storage_location, entry.storage_position)}>
                          <Icon name="storage" /><span className="sr">{entry.card_name}, at </span><span>{entry.storage_position.replace(/^Div:\s*/i, "")}</span>
                        </ButtonLink></span>
                      )}
                      <CheckBox label={<span className="sr">{entry.card_name} pulled</span>} checked={ticked.has(key)} onChange={(event) => tick(key, event.target.checked)} />
                    </>
                  }
                />
              );
            })}
          </List>
        </section>
      ))}
      {data.missing_cards.length > 0 && (
        <section aria-label="Missing">
          <h2>Missing <span>{data.total_cards_missing}</span></h2>
          <List label="Missing cards">
            {data.missing_cards.map((card) => <Row key={card.card_id} before={<Thumb picture={cardPicture(card.card_id)} />} title={card.card_name} detail={`${card.needed} needed, ${card.owned} owned`} figure={`${card.missing} missing`} to={cardAddress(card.card_id)} />)}
          </List>
        </section>
      )}
    </div>
  );
}

const STEP = { level: "Level", rank: "Rank", link: "Link" } as const;

export function StatsTab({ summary }: { summary: Summary | undefined }) {
  if (!summary) return <LoadingRows label="Counting" count={4} />;
  const { counts, archetypes, curve, hand_traps: traps, legality, missing } = summary;
  const most = Math.max(1, ...curve.map(({ main, extra }) => main + extra));
  return (
    <div className="decks-stats">
      <section>
        <h2>Main Deck</h2>
        <Kinds counts={counts} />
        <dl className="decks-facts">
          <dt>Monsters</dt><dd>{counts.monsters}</dd><dt>Spells</dt><dd>{counts.spells}</dd><dt>Traps</dt><dd>{counts.traps}</dd>
          <dt>Extra Deck</dt><dd>{counts.extra}</dd><dt>Side Deck</dt><dd>{counts.side}</dd>
          {counts.unknown > 0 && <><dt>Not in the catalog</dt><dd>{counts.unknown}</dd></>}
        </dl>
      </section>
      <section>
        <h2>Levels, ranks and links</h2>
        {curve.length === 0 ? <p className="small">No monsters.</p> : (
          <ul className="decks-curve">
            {curve.map(({ kind, value, main, extra }) => (
              <li key={`${kind}${value}`}>
                <span>{STEP[kind]} {value}</span>
                <span className="decks-curve-bar" aria-hidden="true"><i style={{ width: `${(main / most) * 100}%` }} /><i className="decks-curve-extra" style={{ width: `${(extra / most) * 100}%` }} /></span>
                <b>{main + extra}</b>
              </li>
            ))}
          </ul>
        )}
      </section>
      <section>
        <h2>Archetypes</h2>
        {archetypes.length === 0 ? <p className="small">None.</p> : <dl className="decks-facts">{archetypes.slice(0, 8).map(({ name, copies }) => [<dt key={`${name} t`}>{name}</dt>, <dd key={name}>{copies}</dd>])}</dl>}
      </section>
      <section>
        <h2>Hand traps <span>{traps.copies}</span></h2>
        <dl className="decks-facts">{traps.cards.map(({ card_id: id, name, copies }) => [<dt key={`${id} t`}><Link to={cardAddress(id)}>{name ?? `Card ${id}`}</Link></dt>, <dd key={id}>{copies}</dd>])}</dl>
      </section>
      {legality.genesys && (
        <section>
          <h2>Points <span>{legality.genesys.points}{legality.genesys.limit !== null && ` of ${legality.genesys.limit}`}</span></h2>
          <dl className="decks-facts">
            {(summary.cards ?? []).filter(({ points }) => points).map(({ card_id: id, name, main, extra, side, points }) => [<dt key={`${id} t`}>{main + extra + side}× {name ?? `Card ${id}`}, {points} each</dt>, <dd key={id}>{(main + extra + side) * points!}</dd>])}
          </dl>
        </section>
      )}
      {missing.length > 0 && (
        <section>
          <h2>Missing cards</h2>
          <dl className="decks-facts">{missing.map(({ card_id: id, name, quantity, price }) => [<dt key={`${id} t`}>{quantity}× <Link to={cardAddress(id)}>{name ?? `Card ${id}`}</Link></dt>, <dd key={id}>{price ? `${eachText(price)} each` : "No price"}</dd>])}</dl>
        </section>
      )}
    </div>
  );
}
