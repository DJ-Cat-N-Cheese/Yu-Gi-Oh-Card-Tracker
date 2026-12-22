import { longDate } from "../data/money";
import { amountIn, dateIn, plain, type Reading } from "../data/reading";
import { anySetCodeIn, type KnownCodes, setCodeIn } from "../data/setCodes";
import { useField } from "./useField";

interface Options<Value> {
  start?: Value | undefined;
  /** Empty is right too; the value is null then. */
  optional?: boolean;
  /** Says what is wrong with a value that was read, e.g. a price of 0. */
  check?: ((value: Value) => string | undefined) | undefined;
}

/** What a field needs from its hook. The field and Save read with the same `read`, so they can never disagree. */
export interface ReadProps<Value> {
  read: (text: string) => Reading<Value>;
  value: string;
}

function useReadField<Value>(readText: (text: string) => Reading<Value>, wrong: string, start: string, { optional = false, check }: Options<Value>) {
  const read = (text: string): Reading<Value> => {
    const reading = readText(text);
    const why = reading.is === "read" ? check?.(reading.value) : undefined;
    return why ? { is: "wrong", why } : reading;
  };
  const field = useField(start, (text) => {
    const reading = read(text);
    if (reading.is === "read" || (reading.is === "empty" && optional)) return undefined;
    return (reading.is === "wrong" && reading.why) || wrong;
  });
  const reading = read(field.value);
  return {
    ...field,
    text: field.value,
    /** Null if it is empty, wrong or not certain; `problem` tells empty and allowed from the others. */
    value: reading.is === "read" ? reading.value : null,
    props: { ...field.props, read },
  };
}

/** An amount in cents, for `AmountField`, and so is `start`. `currency` is the sign that is allowed beside the number. `strict`: see `amountIn`. */
export function useAmount({ currency = "€", strict = false, start, ...options }: Options<number> & { currency?: string; strict?: boolean } = {}) {
  const field = useReadField((text) => amountIn(text, currency, strict), "Enter an amount, for example 12.50", start === undefined ? "" : plain(start), options);
  return { ...field, props: { ...field.props, currency } };
}

/** A day as `2026-12-22`, for `DateField`. `past`: for purchases and sales, which are never in the future. `start` is such a day. */
export function useDay({ past = false, start, ...options }: Options<string> & { past?: boolean } = {}) {
  return useReadField((text) => dateIn(text, { past }), "Enter a date, for example 22.12.2026", start ? longDate(start) : "", options);
}

/** A set code of the catalog, for `SetCodeField`. `known` comes from `knownCodes`. `mayLack`: also of a printing the catalog does not have. */
export function useSetCode({ known, mayLack = false, start = "", ...options }: Options<string> & { known: KnownCodes; mayLack?: boolean }) {
  return useReadField((text) => (mayLack ? anySetCodeIn : setCodeIn)(text, known), "Enter a set code, for example LOB-EN001", start, options);
}
