import { useQuery } from "@tanstack/react-query";

import { messageOf } from "../../api/errors";
import { printingPrice, type Library } from "../../data/library";
import { dayNumber, longDate, money, today } from "../../data/money";
import { collectionName } from "../../data/openCollection";
import { Button } from "../../ui/Button";
import { counted } from "../../ui/Figures";
import { Flag } from "../../ui/Flag";
import { Fold } from "../../ui/Fold";
import { Loading } from "../../ui/Loading";
import { Note } from "../../ui/Note";
import { Price } from "../../ui/Price";
import { RarityStamp } from "../../ui/Rarity";
import { List, Row } from "../../ui/Row";
import { cardPurchasesQuery, fullCardQuery, latestPricesQuery, printingWords, type Schemas, variantOf } from "./queries";

interface Bought {
  code: string | undefined;
  rarity: string | undefined;
  rows: Schemas["CardPurchase"][];
}

/** One group per printing, the open one first. The order says which printing it was; a rarity of the same code is another one. */
function byPrinting(purchases: Schemas["CardPurchase"][], open: { variant: string | undefined; code: string; rarity: string } | undefined): Bought[] {
  const groups = new Map<string, Bought>();
  const alike = new Set<Bought>();
  let first: Bought | undefined;
  for (const one of purchases) {
    const { variant_id: variant, set_code: code, rarity } = one;
    const key = variant ?? `${code ?? ""}|${rarity ?? ""}`.toUpperCase();
    const group = groups.get(key) ?? { code: code ?? undefined, rarity: rarity ?? undefined, rows: [] };
    group.rows.push(one);
    groups.set(key, group);
    if (!open) continue;
    if (variant && variant === open.variant) first = group;
    else if (code?.toUpperCase() === open.code.toUpperCase() && rarity === open.rarity) alike.add(group);
  }
  // A collection can have the printing under another id than the order. With several of this code nobody can say which one it is.
  if (!first && alike.size === 1) [first] = alike;
  const all = [...groups.values()];
  return first ? [first, ...all.filter((one) => one !== first)] : all;
}

type Purchase = Schemas["CardPurchase"];
/** So many of the copies are in the open collection now. */
const here = (one: Purchase): number => one.here ?? one.quantity;

/** `3 copies, €4.50 each`, one part per currency. Only of the copies in the open collection. */
function average(rows: Purchase[]): string {
  const sums = new Map<string, { copies: number; cost: number }>();
  for (const one of rows) {
    const sum = sums.get(one.currency) ?? { copies: 0, cost: 0 };
    sums.set(one.currency, { copies: sum.copies + here(one), cost: sum.cost + one.unit_price * here(one) });
  }
  return [...sums].map(([currency, { copies, cost }]) => `${counted(copies, "copy")}, ${money(cost / copies, currency)} each`).join("; ");
}

/** What was paid for the copies in the open collection, for each printing. What was bought for another collection or is
 * sold by now stands below and does not count. Not there for a card that was never bought. */
export function WhatYouPaid({ library, card, printing, file }: { library: Library; card: number; printing: number; file: string | undefined }) {
  const id = library.cards.id[card]!;
  const { data, error, refetch } = useQuery(cardPurchasesQuery(id, file));
  const full = useQuery(fullCardQuery(id));
  if (error && !data) {
    return <section aria-label="What you paid"><Note kind="bad" action={<Button small onClick={() => void refetch()}>Try again</Button>}>Your purchases could not be loaded. {messageOf(error)}</Note></section>;
  }
  if (!data || data.purchases.length === 0) return null;
  const { printings, rarities } = library;
  const open = printing < 0 ? undefined : { variant: variantOf(library, printing, full.data), code: printings.code[printing]!, rarity: rarities[printings.rarity[printing]!]!.label };
  return (
    <section className="card-part" aria-label="What you paid">
      <h2>What you paid</h2>
      {byPrinting(data.purchases, open).map(({ code, rarity, rows }) => {
        const known = rarities.find((one) => one.label === rarity);
        const name = [code ?? "Printing not known", rarity].filter(Boolean).join(", ");
        const [inside, outside] = [rows.filter((one) => here(one) > 0), rows.filter((one) => here(one) === 0)];
        return (
          <div key={`${rows[0]!.variant_id} ${name}`} className="card-bought">
            <h3>{code ?? "Printing not known"} {known ? <RarityStamp rarity={known} /> : rarity} {inside.length > 0 && <small>{average(inside)}</small>}</h3>
            {inside.length > 0 && <Purchases label={`Purchases of ${name}`} rows={inside} />}
            {outside.length > 0 && file && (
              <>
                <p className="small card-bought-not-here">Not in {collectionName(file)} now</p>
                <Purchases label={`Purchases of ${name}, not in ${collectionName(file)} now`} rows={outside} />
              </>
            )}
          </div>
        );
      })}
      {data.assumed > 0 && <p className="small">Which purchase {data.assumed === 1 ? "one copy" : `${data.assumed.toLocaleString("en-US")} copies`} came from is assumed. It was not recorded.</p>}
      <p className="small">Without postage and fees. They are in the order.</p>
    </section>
  );
}

function Purchases({ label, rows }: { label: string; rows: Purchase[] }) {
  return (
    <List label={label}>
      {rows.map((one, index) => {
        const { order_id: order, language, quantity, condition, first_edition: first, order_date: date, seller, platform, unit_price: price, currency } = one;
        const some = here(one) > 0 && here(one) < quantity && `${here(one)} of ${quantity} still here`;
        return (
          <Row
            // A purchase has no id of its own for a line; the same order may hold a card twice.
            // oxlint-disable-next-line react/no-array-index-key
            key={`${order} ${index}`}
            title={<>{language && <Flag language={language} />} {date ? longDate(date) : "Date unknown"}{quantity > 1 && <small className="card-times"> ×{quantity}</small>}</>}
            detail={[some, seller || platform, condition ?? "Condition not known", first === null || first === undefined ? "Edition not known" : first ? "1st edition" : "Unlimited"].filter(Boolean).join(", ")}
            to={`/money/purchases/${order}`}
            figure={<span className="card-paid">{money(price * quantity, currency)}{quantity > 1 && <small>{money(price, currency)} each</small>}</span>}
          />
        );
      })}
    </List>
  );
}

const SOURCES: Record<string, string> = {
  "legacy-daily": "Earlier daily list,",
  "cardmarket-priceguide": "Cardmarket", cardmarket: "Cardmarket", ygoprodeck: "YGOPRODeck", tcgplayer: "TCGplayer", coolstuffinc: "CoolStuffInc", ebay: "eBay", manual: "Your own price",
};
const TYPES: Record<string, string> = { trend: "trend", avg: "average", avg1: "average of 1 day", avg7: "average of 7 days", avg30: "average of 30 days", market: "market price", low: "cheapest offer", offer: "offer", mid: "middle price", high: "highest offer", sold: "sold for" };
const OLD_AFTER_DAYS = 2;

export function sourceName({ source, price_type: type }: Pick<Schemas["LatestPrice"], "source" | "price_type">): string {
  const name = SOURCES[source.toLowerCase()] ?? source.replace(/^agent:/, "Entered by ");
  return source === "manual" ? name : `${name} ${TYPES[type] ?? type}`;
}

/** Newest price of each source for this printing, and what is only known for the card as a whole. */
export function PricesToday({ library, card, printing }: { library: Library; card: number; printing: number }) {
  const id = library.cards.id[card]!;
  const latest = useQuery(latestPricesQuery(id));
  const full = useQuery(fullCardQuery(id));
  const variant = variantOf(library, printing, full.data);
  const lines = (latest.data ?? []).filter((one) => one.price_type !== "purchase");
  const ofPrinting = lines.filter(({ subject }) => variant !== undefined && subject.variant_id === variant);
  const ofCard = lines.filter(({ subject }) => subject.kind === "card");
  const failed = latest.error ?? full.error;
  return (
    <section className="card-part" aria-label="Prices today">
      <h2>Prices today</h2>
      <p className="small">{printingWords(library, printing)}</p>
      <dl className="card-details">
        <div><dt>Combined</dt><dd><Price price={printingPrice(library, printing)} /></dd></div>
        {ofPrinting.map((line) => <Line key={line.key} line={line} />)}
      </dl>
      {ofCard.length > 0 && (
        <Fold title="For the card, any printing">
          <dl className="card-details">{ofCard.map((line) => <Line key={line.key} line={line} />)}</dl>
        </Fold>
      )}
      {!latest.data && !failed && <Loading lines={2} label="Loading the prices" />}
      {failed && !latest.data && <Note kind="bad" action={<Button small onClick={() => { void latest.refetch(); void full.refetch(); }}>Try again</Button>}>The prices of the sources could not be loaded.</Note>}
    </section>
  );
}

function Line({ line }: { line: Schemas["LatestPrice"] }) {
  const { point: { t: at, p: price, url }, currency } = line;
  const age = dayNumber(today()) - dayNumber(at);
  const name = sourceName(line);
  return (
    <div>
      <dt>{url && url.startsWith("https://") ? <a href={url} target="_blank" rel="noreferrer">{name}</a> : name}{age > OLD_AFTER_DAYS && `, ${age <= 30 ? `${age} days ago` : longDate(at)}`}</dt>
      <dd>{money(price, currency)}</dd>
    </div>
  );
}
