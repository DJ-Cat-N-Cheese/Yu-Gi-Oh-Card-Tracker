import { signed } from "./words";

/** The sign stands in front, so it is never said by colour alone. */
export const Difference = ({ cents }: { cents: number }) => <span className={cents > 0 ? "sealed-up" : cents < 0 ? "sealed-down" : undefined}>{signed(cents)}</span>;
