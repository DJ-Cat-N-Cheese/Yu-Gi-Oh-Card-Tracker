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

const SOURCE: Record<KnownRate["source"], string> = { ecb: "European Central Bank", hand: "Entered by you" };

/**
 * The exchange rate of a purchase, for `RateField`. It fills itself with the rate of that day and follows the date and
 * the currency, until somebody types; an emptied field fills itself again. `date`: null while there is none.
 *
 *     const rate = useRate({ currency, date: day.value });
 *     {currency !== "EUR" && <RateField currency={currency} amount={35} {...rate.props} />}
 */
export function useRate({ currency, date, stored }: { currency: string; date: string | null; stored?: Stored | undefined }) {
  const isForeign = currency !== "EUR";
  const { data, error } = useQuery({ ...rateQuery(currency, date ?? ""), enabled: isForeign && date !== null });
  const known = isForeign && date !== null ? (data?.rate ?? null) : null;
  const before = stored?.currency === currency && stored.rate !== null ? stored : undefined;
  const [isTyped, setTyped] = useState(before !== undefined && before.source !== "ecb" && before.source !== "hand");
  const field = useField(before ? rateText(before.rate) : "", (text) => (text.trim() === "" ? undefined : checkRate(text)));
  const [of, setOf] = useState(currency);
  if (of !== currency) { // a rate belongs to its currency
    setOf(currency);
    setTyped(false);
  }
  const kept = before && before.date === date && (before.source === "ecb" || before.source === "hand") ? { day: before.day ?? before.date!, source: before.source } : undefined;
  const filled = kept ? rateText(before!.rate) : (known?.per_eur ?? "");
  if (!isTyped && field.value !== filled) field.set(filled);

  const from = kept ?? known;
  const hint = isTyped ? known && `Listed: ${known.per_eur}, ${longDate(known.day)}`
    : from ? `${SOURCE[from.source]}, ${longDate(from.day)}`
      : date === null ? "Enter the day, and its rate is looked up"
        : data === undefined && !error ? "Looking up the rate of that day"
          : "No rate is known for that day. Without one this is not in Profit and loss";
  const put = (text: string, typed: boolean) => {
    setTyped(typed);
    field.set(text);
  };
  return {
    problem: isForeign ? field.problem : undefined,
    show: field.show,
    /** For the server. `null` for euro, and where the server keeps or finds the rate of the day itself. */
    value: !isForeign || field.problem !== undefined ? null : isTyped ? rateOf(field.value, before?.rate) : kept ? null : (known?.eur ?? null),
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
