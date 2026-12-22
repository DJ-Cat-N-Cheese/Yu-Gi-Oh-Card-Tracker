import { type Change, signed } from "./words";

/** `+12 added` */
export function Sum({ change, copies }: { change: Change; copies: number }) {
  return <span className={`history-sum history-sum--${change}`}><b>{signed(change, copies)}</b> {change}</span>;
}
