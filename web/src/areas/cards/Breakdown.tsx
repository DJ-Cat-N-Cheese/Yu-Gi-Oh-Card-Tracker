import "./breakdown.css";

import { type Library, saysItself } from "../../data/library";
import type { Result } from "../../data/query/evaluate";
import { clearFilter, type Filter, FILTER_LABELS } from "../../data/query/filter";
import { Dialog } from "../../ui/Dialog";
import { Flag } from "../../ui/Flag";
import { RarityStamp } from "../../ui/Rarity";
import { PARTS, sharesOf } from "../../data/query/shares";

interface BreakdownProps {
  open: boolean;
  onClose: () => void;
  library: Library;
  stacks: Result | undefined;
  filter: Filter;
  onFilter: (filter: Filter) => void;
}

/** What the figures consist of. A line leads to its cards. */
export function Breakdown({ open, onClose, library, stacks, filter, onFilter }: BreakdownProps) {
  const shares = stacks && sharesOf(library, stacks);
  return (
    <Dialog open={open} onClose={onClose} title="What this consists of" wide>
      {!shares || stacks.totals.copies === 0 ? <p>There are no copies among these cards.</p> : (
        <div className="cards-parts">
          {PARTS.map((part) => {
            const most = shares[part][0]?.copies ?? 1;
            return (
              <section key={part} aria-label={FILTER_LABELS[part]}>
                <h3>{FILTER_LABELS[part]}</h3>
                <ul>
                  {shares[part].map(({ value, label, copies }) => {
                    const rarity = part === "rarities" ? library.rarities.find((one) => one.label === value) : undefined;
                    return (
                      <li key={value}>
                        <button
                          type="button"
                          onClick={() => {
                            onFilter({ ...clearFilter(filter, part), [part]: [value] });
                            onClose();
                          }}
                        >
                          <span>{rarity?.known && <RarityStamp rarity={rarity} room="wraps" />}{part === "languages" && <Flag language={value} />}{rarity ? !saysItself(rarity) && value : label}</span>
                          <span className="cards-parts-bar"><i style={{ width: `${(copies / most) * 100}%` }} /></span>
                          <b>{copies.toLocaleString("en-US")}<span className="sr">{copies === 1 ? " copy" : " copies"}, show only these</span></b>
                        </button>
                      </li>
                    );
                  })}
                </ul>
              </section>
            );
          })}
        </div>
      )}
    </Dialog>
  );
}
