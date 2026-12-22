import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { checkRate, type KnownRate, rateOf, rateText } from "../data/currency";
import { longDate } from "../data/money";
import { rateQuery } from "../data/rates";
import { useField } from "./useField";

interface Stored {
  currency: string;
  date: string | null;
  /** EUR for one unit, as the server keeps it. */
  rate: string | null;
  /** `null`: from before this was kept; then it counts as typed. */
  source: "ecb" | "hand" | "typed" | null;
  /** Of the rate. */
  day: string | null;
}

export const RATE_SOURCE: Record<KnownRate["source"], string> = { ecb: "European Central Bank", hand: "Entered by you" };

export const isListed = (source: Stored["source"]): source is KnownRate["source"] => source === "ecb" || source === "hand";

/**
 * The exchange rate of a purchase, for `RateField`. It fills itself with the rate of that day and follows the date and
 * the currency, until somebody types; an emptied field fills itself again. `date`: null while there is none.
 *
 *     const rate = useRate({ currency, date: day.value });
 *     {currency !== "EUR" && <RateField currency={currency} amount={35} {...rate.props} />}
 */
export function useRate({ currency, date, stored }: { currency: string; date: string | null; stored?: Stored | undefined }) {
  const isForeign = currency !== "EUR";
  const { data, error } = useQuery(rateQuery(currency, date ?? ""));
  const known = isForeign && date !== null ? (data?.rate ?? null) : null;
  const before = stored?.currency === currency && stored.rate !== null ? stored : undefined;
  const [isTyped, setTyped] = useState(before !== undefined && !isListed(before.source));
  const field = useField(before ? rateText(before.rate) : "", (text) => (text.trim() === "" ? undefined : checkRate(text)));
  const [of, setOf] = useState(currency);
  if (of !== currency) { // a rate belongs to its currency
    setOf(currency);
    setTyped(false);
  }
  const kept = before && before.date === date && isListed(before.source) ? { day: before.day ?? before.date!, source: before.source } : undefined;
  const filled = kept ? rateText(before!.rate) : (known?.per_eur ?? "");
  if (!isTyped && field.value !== filled) field.set(filled);

  const from = kept ?? known;
  const hint = isTyped ? known && `Listed: ${known.per_eur}, ${longDate(known.day)}`
    : from ? `${RATE_SOURCE[from.source]}, ${longDate(from.day)}`
      : date === null ? "Enter the day, and its rate is looked up"
        : data === undefined ? error ? "The rate could not be looked up. If the server knows it, it counts" : "Looking up the rate of that day"
          : "No rate is known for that day. Without one this is not in Profit and loss";
  const put = (text: string, typed: boolean) => {
    setTyped(typed);
    field.set(text);
  };
  const typed = isForeign && isTyped && field.problem === undefined ? rateOf(field.value, before?.rate) : null;
  return {
    problem: isForeign ? field.problem : undefined,
    show: field.show,
    /** For the server: what somebody entered, or `null`: then the rate of the day counts, and the server finds it. */
    sent: typed === null ? { fx_rate: null } : { fx_rate: typed, fx_source: "typed" as const },
    typed,
    /** The same as people read it, for `useFormStart`; empty while the rate of the day counts. */
    entered: typed === null ? (isTyped ? field.value.trim() : "") : rateText(typed),
    /** What another device entered; empty: the rate of the day again. */
    enter: (text: string) => put(text, text !== ""),
    /** What will count, EUR for one unit, as far as it is known here. */
    counts: isTyped || !isForeign ? typed : kept ? before!.rate : (known?.eur ?? null),
    props: {
      ...field.props, hint, known,
      onChange: (event: Parameters<typeof field.props.onChange>[0]) => {
        setTyped(true);
        field.props.onChange(event);
      },
      onBlur: () => {
        if (field.value.trim() === "") setTyped(false);
        field.props.onBlur();
      },
      onUse: () => put(known?.per_eur ?? "", false),
    },
  };
}
