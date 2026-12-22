import type { Rate, Rates } from "../../data/rates";

const USUAL = ["USD", "GBP", "CHF", "JPY"];
const MOST = 6;

/** The currencies somebody paid in come first, filled up with the usual ones; the others by their letters. */
export function rateRows({ today, used }: Pick<Rates, "today" | "used">): { first: Rate[]; more: Rate[] } {
  const names = [...new Set([...used.slice(0, MOST), ...USUAL])].slice(0, Math.max(MOST, USUAL.length));
  const first = names.flatMap((name) => today.find(({ currency }) => currency === name) ?? []);
  return { first, more: today.filter((rate) => !first.includes(rate)) };
}

/** More than a fifth away from the known rate: perhaps the wrong way round. */
export const seemsWrong = (typed: string, listed: string): boolean => {
  const part = Number(typed.trim().replace(",", ".")) / Number(listed);
  return part < 0.8 || part > 1.25;
};
