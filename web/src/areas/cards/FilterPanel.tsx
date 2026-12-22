import { useMemo, useState } from "react";

import type { Library } from "../../data/library";
import { activeFilters, clearFilter, type Filter, FILTER_LABELS, filterOptions, resetFilters } from "../../data/query/filter";
import { Button } from "../../ui/Button";
import { Chip, Chips } from "../../ui/Chip";
import { Dialog } from "../../ui/Dialog";
import { CheckBox } from "../../ui/Field";
import { Fold } from "../../ui/Fold";
import { RangeField } from "../../ui/RangeField";
import { filterWords } from "./filterWords";
import { type ListFilter, Options } from "./FilterDialog";

type RangeFilter = "attack" | "defense" | "level" | "link" | "scale" | "price" | "copies";
type Part = ListFilter | RangeFilter | "firstEdition";
const GROUPS: { title: string; parts: Part[] }[] = [
  { title: "Printing", parts: ["rarities", "sets", "price"] },
  { title: "My copies", parts: ["storages", "languages", "conditions", "firstEdition", "copies"] },
  { title: "The card itself", parts: ["kinds", "attributes", "categories", "races", "archetypes", "level", "attack", "defense", "link", "arrows", "scale"] },
];
/** Where the sliders end. What lies beyond can be typed, and an open end leaves nothing out. */
const ENDS: Record<RangeFilter, { min: number; max: number; step?: number }> = {
  attack: { min: 0, max: 5000, step: 100 },
  defense: { min: 0, max: 5000, step: 100 },
  level: { min: 0, max: 13 },
  link: { min: 1, max: 8 },
  scale: { min: 0, max: 13 },
  price: { min: 0, max: 200 },
  copies: { min: 1, max: 20 },
};
/** Up to this many choices stand side by side; more get a search field. */
const SIDE_BY_SIDE = 16;

interface FilterPanelProps {
  open: boolean;
  onClose: () => void;
  library: Library;
  filter: Filter;
  /** How many rows the list has with these filters. */
  rows: string;
  onChange: (filter: Filter) => void;
}

/** Every filter. The list behind follows at once. */
export function FilterPanel({ open, onClose, library, filter, rows, onChange }: FilterPanelProps) {
  const active = activeFilters(filter);
  const options = useMemo(() => filterOptions(library), [library]);
  return (
    <Dialog
      open={open}
      onClose={onClose}
      title="Filters"
      wide
      actions={
        <>
          <Button disabled={active.length === 0} onClick={() => onChange(resetFilters(filter))}>{active.length > 0 ? `Clear ${active.length}` : "Clear"}</Button>
          <Button look="main" onClick={onClose}>Show {rows}</Button>
        </>
      }
    >
      <div className="cards-panel">
        {active.length > 0 && (
          <Chips label="Active filters">
            {active.map((name) => (
              <Chip key={name} on icon="close" onChange={() => onChange(clearFilter(filter, name))}>{`${FILTER_LABELS[name]}: ${filterWords(library, filter, name)}`}</Chip>
            ))}
          </Chips>
        )}
        {GROUPS.map(({ title, parts }, index) => {
          const set = parts.filter((part) => active.includes(part)).length;
          return (
            <Fold key={title} open={index === 0 || set > 0} title={<>{title} {set > 0 && <small>{set} active</small>}</>}>
              <div className="cards-panel-group">
                {parts.map((part) => <PartOf key={part} part={part} library={library} options={options} filter={filter} onChange={onChange} />)}
              </div>
            </Fold>
          );
        })}
      </div>
    </Dialog>
  );
}

const isRange = (part: Part): part is RangeFilter => part in ENDS;

function PartOf({ part, library, options, filter, onChange }: { part: Part; library: Library; options: ReturnType<typeof filterOptions>; filter: Filter; onChange: (filter: Filter) => void }) {
  const [opened] = useState(() => part !== "firstEdition" && !isRange(part) && filter[part].length > 0);
  if (part === "firstEdition") {
    const { firstEdition } = filter;
    return (
      <div className="cards-panel-part">
        <h3>{FILTER_LABELS[part]}</h3>
        <Chips label={FILTER_LABELS[part]}>
          {([[true, "1st edition"], [false, "Not 1st edition"]] as const).map(([value, label]) => (
            <Chip key={label} on={firstEdition === value} onChange={(on) => onChange({ ...filter, firstEdition: on ? value : undefined })}>{label}</Chip>
          ))}
        </Chips>
      </div>
    );
  }
  if (isRange(part)) {
    const { min, max } = filter[part];
    return (
      <div className="cards-panel-part">
        <RangeField
          label={part === "price" ? "Price today, in euro" : FILTER_LABELS[part]}
          {...ENDS[part]}
          value={{ from: min ?? null, to: max ?? null }}
          onChange={({ from, to }) => onChange({ ...filter, [part]: { ...filter[part], min: from ?? undefined, max: to ?? undefined } })}
        />
        {part === "price" && (min !== undefined || max !== undefined) && (
          <CheckBox label="Include cards without a price" checked={filter.price.unpriced === true} onChange={(event) => onChange({ ...filter, price: { ...filter.price, unpriced: event.target.checked } })} />
        )}
      </div>
    );
  }
  const chosen = filter[part];
  const set = (values: string[]) => onChange({ ...filter, [part]: values });
  const choices = options[part];
  if (choices.length === 0) return null;
  if (choices.length <= SIDE_BY_SIDE) {
    return (
      <div className="cards-panel-part">
        <h3>{FILTER_LABELS[part]}</h3>
        <Chips label={FILTER_LABELS[part]}>
          {choices.map(({ value, label }) => (
            <Chip key={value} on={chosen.includes(value)} onChange={(on) => set(on ? [...chosen, value] : chosen.filter((other) => other !== value))}>{label}</Chip>
          ))}
        </Chips>
      </div>
    );
  }
  return (
    <Fold open={opened} title={<>{FILTER_LABELS[part]} <small>{chosen.length > 0 ? filterWords(library, filter, part) : `${choices.length.toLocaleString("en-US")} to choose from`}</small></>}>
      <Options name={part} library={library} chosen={chosen} onChange={set} />
    </Fold>
  );
}
