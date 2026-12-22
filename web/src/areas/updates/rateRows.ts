import type { Rate, Rates } from "../../data/rates";

const FIRST = "USD";
const USUAL = ["GBP", "CHF", "JPY"];

/** The dollar, the currencies somebody paid in, the usual ones, and `more`: by their letters, so that each keeps its place. */
export function rateRows({ today, used }: Pick<Rates, "today" | "used">): { first: Rate[]; more: Rate[] } {
  const names = [...new Set([FIRST, ...used.toSorted(), ...USUAL])];
  const first = names.flatMap((name) => today.find(({ currency }) => currency === name) ?? []);
  return { first, more: today.filter((rate) => !first.includes(rate)).toSorted((a, b) => (a.currency < b.currency ? -1 : 1)) };
}

/** More than a fifth away from the known rate: perhaps the wrong way round. */
export const seemsWrong = (typed: string, listed: string): boolean => {
  const part = Number(typed.trim().replace(",", ".")) / Number(listed);
  return part < 0.8 || part > 1.25;
};
