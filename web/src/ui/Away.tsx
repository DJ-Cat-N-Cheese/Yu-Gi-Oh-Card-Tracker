import type { ReactNode } from "react";

import { Icon } from "./Icon";

const NEW_TAB = "M14 4h6v6M20 4l-9 9M18 14v6H4V6h6";

/** A button to a page of Cardmarket, in a new tab. A magnifier: not the page of this printing, only a search for it. */
export function Away({ to, name, isSearch = false, children }: { to: string; name?: string; isSearch?: boolean; children: ReactNode }) {
  return <a className="btn btn--small" href={to} target="_blank" rel="noopener noreferrer" aria-label={name}>{children}<Icon name={isSearch ? "search" : NEW_TAB} /></a>;
}
