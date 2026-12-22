import { type ReactNode, useState } from "react";

import type { Library } from "../../data/library";
import { activeFilters, clearFilter, type Filter, FILTER_LABELS, resetFilters, type ResettableFilter } from "../../data/query/filter";
import { filterWords } from "../../data/query/filterWords";
import { Button } from "../Button";
import { Chip, FilterChip } from "../Chip";
import { loadLater } from "../loadLater";
import { reloadPage } from "../reloadPage";
import { Note } from "../Note";
import type { ListFilter } from "./FilterDialog";

const windows = loadLater(() => import("./windows"));

interface FiltersProps {
  library: Library | undefined;
  filter: Filter;
  onChange: (filter: Filter) => void;
  /** The filters with a chip of their own. Any other that is set gets one as well. */
  own: readonly ListFilter[];
  /** How many rows the list has with these filters: `12 cards`. */
  rows: string;
}

/** The filters of a list of cards: `chips` belong into the bar above it, `dialogs` anywhere on the page. */
export function useFilters({ library, filter, onChange, own, rows }: FiltersProps): { chips: ReactNode; dialogs: ReactNode } {
  const [open, setOpen] = useState<ListFilter | "all">();
  const { module: parts, failed } = windows.useWindows(open !== undefined);
  if (!library) return { chips: null, dialogs: null };
  const active = activeFilters(filter);
  const isList = (name: ResettableFilter): name is ListFilter => Array.isArray(filter[name]);
  return {
    chips: (
      <>
        {[...own, ...active.filter((name) => !(own as readonly string[]).includes(name))].map((name) => (
          <FilterChip
            key={name}
            label={FILTER_LABELS[name]}
            value={active.includes(name) ? filterWords(library, filter, name) : undefined}
            onOpen={() => setOpen(isList(name) ? name : "all")}
            onClear={() => onChange(clearFilter(filter, name))}
          />
        ))}
        {active.length > 1 && <Button look="quiet" small onClick={() => onChange(resetFilters(filter))}>Clear filters</Button>}
        <Chip on={false} icon="filter" onChange={() => setOpen("all")}>{own.length > 0 ? "More filters" : "Filters"}</Chip>
      </>
    ),
    dialogs: (
      <>
        {failed && open && <Note kind="bad" action={<Button small onClick={reloadPage}>Reload the page</Button>}>This window could not be loaded.</Note>}
        {parts && (
          <>
            <parts.FilterDialog name={open === "all" ? undefined : open} library={library} filter={filter} onChange={onChange} onClose={() => setOpen(undefined)} />
            <parts.FilterPanel open={open === "all"} library={library} filter={filter} rows={rows} onChange={onChange} onClose={() => setOpen(undefined)} />
          </>
        )}
      </>
    ),
  };
}
