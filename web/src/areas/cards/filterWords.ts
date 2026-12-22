import type { Library } from "../../data/library";
import { type Filter, filterOptions, type ResettableFilter } from "../../data/query/filter";

/** What a set filter says: `Ultra Rare +2`, `from €2`, `1 to 4`. */
export function filterWords(library: Library, filter: Filter, name: ResettableFilter): string {
  const value = filter[name];
  if (Array.isArray(value)) {
    const [first = "", ...more] = value;
    const label = filterOptions(library)[name as keyof ReturnType<typeof filterOptions>].find((option) => option.value === first)?.label ?? first;
    return more.length > 0 ? `${label} +${more.length}` : label;
  }
  if (typeof value !== "object") return value ? "1st edition" : "Not 1st edition";
  const text = (amount: number) => `${name === "price" ? "€" : ""}${amount.toLocaleString("en-US")}`;
  const { min, max } = value;
  if (min === undefined) return `up to ${text(max!)}`;
  if (max === undefined) return `from ${text(min)}`;
  return min === max ? text(min) : `${text(min)} to ${text(max)}`;
}
