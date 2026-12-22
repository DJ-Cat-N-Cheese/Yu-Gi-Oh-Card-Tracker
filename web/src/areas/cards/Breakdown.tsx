import "./breakdown.css";

import type { Library } from "../../data/library";
import type { Result } from "../../data/query/evaluate";
import { clearFilter, type Filter, FILTER_LABELS, filterOptions } from "../../data/query/filter";
import { Dialog } from "../../ui/Dialog";
import { Flag } from "../../ui/Flag";
import { counted } from "../../ui/Figures";
import { RarityStamp } from "../../ui/Rarity";

type Part = "rarities" | "languages" | "conditions" | "kinds";
const PARTS: Part[] = ["rarities", "languages", "conditions", "kinds"];

interface Share {
  value: string;
  label: string;
  copies: number;
}

/** How the copies on show are spread, the most first. `stacks` is the question of the page asked for stacks. */
export function sharesOf(library: Library, stacks: Result): Record<Part, Share[]> {
  const { rarities, printings, languages, conditions, cards } = library;
  const sums: Record<Part, Map<string, number>> = { rarities: new Map(), languages: new Map(), conditions: new Map(), kinds: new Map() };
  stacks.stack.forEach((stack, row) => {
    const copies = stacks.copies[row]!;
    if (stack < 0 || copies === 0) return;
    const names: Record<Part, string> = {
      rarities: rarities[printings.rarity[stacks.printing[row]!]!]!.label,
      languages: languages[library.stacks.language[stack]!]!,
      conditions: conditions[library.stacks.condition[stack]!]!,
      kinds: cards.kind[stacks.card[row]!] ?? "",
    };
    for (const part of PARTS) sums[part].set(names[part], (sums[part].get(names[part]) ?? 0) + copies);
  });
  const options = filterOptions(library);
  const list = (part: Part) =>
    [...sums[part]]
      .map(([value, copies]) => ({ value, copies, label: options[part].find((option) => option.value === value)?.label ?? (value || "Not known") }))
      .toSorted((a, b) => b.copies - a.copies);
  return { rarities: list("rarities"), languages: list("languages"), conditions: list("conditions"), kinds: list("kinds") };
}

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
        <div className="breakdown">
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
                          aria-label={`${label}: ${counted(copies, "copy")}. Show only these`}
                          onClick={() => {
                            onFilter({ ...clearFilter(filter, part), [part]: [value] });
                            onClose();
                          }}
                        >
                          <span>{rarity?.known && <RarityStamp rarity={rarity} />}{part === "languages" && <Flag language={value} />}{rarity ? value : label}</span>
                          <span className="breakdown-bar"><i style={{ width: `${(copies / most) * 100}%` }} /></span>
                          <b>{copies.toLocaleString("en-US")}</b>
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
