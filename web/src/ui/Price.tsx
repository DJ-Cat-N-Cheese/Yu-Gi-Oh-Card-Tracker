import "./Price.css";

import { type PriceValue, dayNumber, longDate, money, shortDate, today, type TotalValue } from "../data/money";

const OLD_AFTER_DAYS = 2;

/** What a price is called when it is read out, or shown in a line of text. */
export function priceText(price: PriceValue): string {
  if (price.amount === null || price.state === "none") return "No price";
  const amount = money(price.amount, price.currency);
  const from = price.from ? "from " : "";
  if (price.state === "medium") return `${from}about ${amount}, sources differ`;
  if (price.state === "low") return `${from}about ${amount}, uncertain`;
  if (price.state === "offer_only") return `from ${amount}, cheapest offer`;
  if (price.state === "converted") return `${from}${amount}, converted US price`;
  return from + amount;
}

interface PriceProps {
  /** Undefined while prices are still loading. */
  price: PriceValue | undefined;
  /** In a narrow tile: always the short sign `≈`, never `about`. */
  narrow?: boolean;
}

/** A price with the sign that says how sure it is. The reason is on the card's page. */
export function Price({ price, narrow = false }: PriceProps) {
  if (!price) return <span className="price price--loading"><span className="sr">Loading price</span><span className="bone" aria-hidden="true" /></span>;
  const { amount, currency, state, date } = price;
  if (amount === null || state === "none") return <span className="price price--none">No price</span>;
  const old = date && dayNumber(today()) - dayNumber(date) > OLD_AFTER_DAYS ? date : undefined;
  const from = price.from || state === "offer_only" ? "from " : "";
  const sign = state === "medium" || (state === "low" && narrow) ? "≈ " : state === "low" ? "about " : "";
  const before = from + sign;
  return (
    <span className={`price price--${state}`} data-tip={state === "normal" ? undefined : signOf(state)}>
      <span aria-hidden="true">
        {before && <span className="price-sign">{before}</span>}
        <span className="price-amount">{money(amount, currency)}</span>
        {state === "converted" && <span className="price-us">US</span>}
        {old && !narrow && <small>{shortDate(old)}</small>}
      </span>
      <span className="sr">{priceText(price) + (old ? `, last price ${longDate(old)}` : "")}</span>
    </span>
  );
}

function signOf(state: PriceValue["state"]): string {
  if (state === "medium") return "The sources differ";
  if (state === "low") return "Uncertain price";
  if (state === "offer_only") return "Cheapest offer, not a market price";
  return "US price, converted";
}

/** A sum, and what is not sure or not in it. */
export function PriceTotal({ total: { amount, currency, uncertain, copiesWithoutPrice } }: { total: TotalValue }) {
  const notes = [
    uncertain > 0 && `${money(uncertain, currency)} of it uncertain`,
    copiesWithoutPrice > 0 && `${copiesWithoutPrice === 1 ? "1 copy" : `${copiesWithoutPrice.toLocaleString("en-US")} copies`} without a price`,
  ].filter(Boolean);
  return (
    <span className="price-total">
      <span className="price">{money(amount, currency)}</span>
      {notes.length > 0 && <small>{notes.join(" · ")}</small>}
    </span>
  );
}
