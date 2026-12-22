import { useDeferredValue, useMemo, useState } from "react";

import { cardAddress, cardPicture } from "../../data/addresses";
import { type Limits, limitWord } from "../../data/banLists";
import { useServerHits } from "../../data/catalog";
import { useChoice } from "../../data/choice";
import type { Library } from "../../data/library";
import { evaluate, rowPrice, type Sort, SORT_LABELS, sortBy, type SortKey } from "../../data/query/evaluate";
import { activeFilters, EMPTY_FILTER, type Filter, FILTER_LABELS, filterOptions, type Range, resetFilters } from "../../data/query/filter";
import { Button, IconButton } from "../../ui/Button";
import { Chip, Chips, MenuChip } from "../../ui/Chip";
import { Combobox } from "../../ui/Combobox";
import { Dialog } from "../../ui/Dialog";
import { BoardCard } from "../../ui/dnd/Board";
import { SearchInput } from "../../ui/Field";
import { Icon } from "../../ui/Icon";
import { Link } from "../../ui/Link";
import { Price } from "../../ui/Price";
import { RangeField } from "../../ui/RangeField";
import { useHinted } from "./cardFacts";
import { type Cards, copies, type Look, type Section } from "./deck";

const FIRST = 40;
const SORTED_BY: SortKey[] = ["name", "attack", "defense", "level", "newest", "price", "copies", "set_code"];

export interface AddSearch {
  filter: Filter;
  sort: Sort;
}
/** The orders as they are remembered: `name`, or `-name` for the other way round. */
const ORDERS = SORTED_BY.flatMap((key) => [key, `-${key}`]);
const orderOf = ({ key, descending }: Sort): string => (descending === sortBy(key).descending ? key : `-${key}`);
export function sortOf(order: string): Sort {
  const sort = sortBy(order.replace(/^-/, "") as SortKey);
  return order.startsWith("-") ? { ...sort, descending: !sort.descending } : sort;
}

/** The order and "Owned" hold for every deck, on every device. What is looked for starts anew. */
export function useAddSearch(): [AddSearch, (next: AddSearch) => void] {
  const [order, setOrder] = useChoice("deck_search.sort", "name", ORDERS);
  const [owned, setOwned] = useChoice("deck_search.owned", true);
  const [filter, setFilter] = useState<Filter>(EMPTY_FILTER);
  const search = useMemo<AddSearch>(() => ({ filter: { ...filter, owned: owned ? "owned" : "all" }, sort: sortOf(order) }), [filter, owned, order]);
  const change = (next: AddSearch) => {
    setFilter(next.filter);
    if (orderOf(next.sort) !== order) setOrder(orderOf(next.sort));
    if ((next.filter.owned === "owned") !== owned) setOwned(next.filter.owned === "owned");
  };
  return [search, change];
}

interface AddCardsProps {
  library: Library;
  cards: Cards;
  look: Look;
  limits: Limits;
  locked: boolean;
  /** Off: nothing counts as owned, so nothing says so. */
  counting: boolean;
  search: AddSearch;
  onSearch: (search: AddSearch) => void;
  onAdd: (passcode: number, section: Section) => void;
  /** In a window over the page there is nothing to drag to. */
  drag: boolean;
}

/** Finds cards and puts them into the deck. Enter takes the first one. */
export function AddCards({ library, cards, look, limits, locked, counting, search: asked, onSearch: onAsk, onAdd, drag }: AddCardsProps) {
  const search = useMemo<AddSearch>(() => (counting ? asked : { ...asked, filter: { ...asked.filter, owned: "all" } }), [asked, counting]);
  // Without counting nothing is owned, which is not a choice to remember.
  const onSearch = (next: AddSearch) => onAsk(counting ? next : { ...next, filter: { ...next.filter, owned: asked.filter.owned } });
  const { filter, sort } = search;
  const [more, setMore] = useState({ for: filter, count: FIRST });
  const [choosing, setChoosing] = useState(false);
  const hinted = useHinted();
  const text = useDeferredValue(filter.text);
  const serverHits = useServerHits(filter.text);
  const result = useMemo(
    () => evaluate(library, { filter: { ...filter, text }, sort: text.trim() && sort.key === "name" ? sortBy("relevance") : sort, view: "cards", serverHits }),
    [library, filter, text, sort, serverHits],
  );
  const total = result.totals.rows;
  const shown = Math.min(total, more.for === filter ? more.count : FIRST);
  const change = (changes: Partial<Filter>) => onSearch({ ...search, filter: { ...filter, ...changes } });
  const set = activeFilters(filter).length;
  const first = total > 0 ? library.cards.images[result.card[0]!]?.[0] : undefined;
  return (
    <div className="decks-add">
      <form
        onSubmit={(event) => {
          event.preventDefault();
          if (first !== undefined && !locked && filter.text.trim() && text === filter.text) onAdd(first, "main");
        }}
      >
        <SearchInput label="Find a card" value={filter.text} onChange={(next) => change({ text: next })} />
      </form>
      <Chips label="Filters">
        {counting && <Chip on={filter.owned === "owned"} onChange={(on) => change({ owned: on ? "owned" : "all" })}>Owned</Chip>}
        <Chip on={set > 0} icon="filter" onChange={() => setChoosing(true)}>{set > 0 ? `Filters ${set}` : "Filters"}</Chip>
        <MenuChip
          label="Sort"
          on={false}
          entries={[
            ...SORTED_BY.map((key) => ({ label: SORT_LABELS[key], checked: sort.key === key, onSelect: () => onSearch({ filter, sort: sortBy(key) }) })),
            "line",
            { label: "Reversed", checked: sort.descending !== sortBy(sort.key).descending, onSelect: () => onSearch({ filter, sort: { ...sort, descending: !sort.descending } }) },
          ]}
        >
          {SORT_LABELS[sort.key]}
        </MenuChip>
      </Chips>
      <ul className="decks-found" aria-label="Cards found">
        {Array.from({ length: shown }, (_, row) => {
          const card = result.card[row]!;
          const image = library.cards.images[card]![0] ?? library.cards.id[card]!;
          const name = library.cards.name[card]!;
          const inDeck = copies(cards, image, look);
          const word = limitWord(limits.allowed(image));
          const points = limits.points?.(image);
          const inside = (lift: Record<string, unknown>) => (
            <>
              <span className="decks-grab" {...hinted(image)} {...lift} tabIndex={-1}><img src={cardPicture(image)} alt="" loading="lazy" draggable={false} /></span>
              <span className="decks-found-text" {...hinted(image)}>
                <Link to={cardAddress(library.cards.id[card]!)}>{name}</Link>
                <small>
                  {counting && <><Icon name="copies" /><span className="sr">Owned: </span>{result.copies[row]} </>}<Price price={rowPrice(library, result, row)} narrow />
                  {inDeck > 0 && <span className="decks-in">{inDeck} in the deck</span>}
                  {word && <span className="decks-word">{word}</span>}
                  {!!points && <span className="decks-word">{points} points</span>}
                </small>
              </span>
              <Button small disabled={locked} aria-label={`${name} to the Side Deck`} onClick={() => onAdd(image, "side")}>Side</Button>
              <IconButton icon="plus" label={`Add ${name}`} disabled={locked} onClick={() => onAdd(image, "main")} />
            </>
          );
          return drag
            ? <BoardCard key={image} id={`add:${image}`} name={name} picture={<img className="decks-lifted" src={cardPicture(image)} alt="" />}>{inside}</BoardCard>
            : <li key={image}>{inside({})}</li>;
        })}
      </ul>
      {shown < total && <Button wide onClick={() => setMore({ for: filter, count: shown + FIRST })}>Show more, {(total - shown).toLocaleString("en-US")} left</Button>}
      {total === 0 && (
        <div className="decks-nothing">
          <p>No card matches.</p>
          {filter.owned === "owned" && <Button small onClick={() => change({ owned: "all" })}>Look in all cards</Button>}
          {set > 0 && <Button small onClick={() => onSearch({ filter: resetFilters(filter), sort })}>Clear filters</Button>}
        </div>
      )}
      <span className="sr" role="status">{filter.text && `${total.toLocaleString("en-US")} found`}</span>
      <Filters open={choosing} library={library} filter={filter} found={total} onChange={(next) => onSearch({ filter: next, sort })} onClose={() => setChoosing(false)} />
    </div>
  );
}

const LISTS = ["kinds", "categories", "attributes", "races", "archetypes", "sets", "rarities", "languages", "conditions", "storages"] as const;
const RANGES = [
  { name: "level", max: 13, step: 1 }, { name: "attack", max: 5000, step: 100 }, { name: "defense", max: 5000, step: 100 },
  { name: "link", max: 8, step: 1 }, { name: "scale", max: 13, step: 1 }, { name: "price", max: 100, step: 1 }, { name: "copies", max: 20, step: 1 },
] as const;
const FIRST_FILTERS = 5;

function Filters({ open, library, filter, found, onChange, onClose }: { open: boolean; library: Library; filter: Filter; found: number; onChange: (filter: Filter) => void; onClose: () => void }) {
  const options = useMemo(() => (open ? filterOptions(library) : undefined), [open, library]);
  const field = (name: (typeof LISTS)[number]) => {
    if (!options) return null;
    const chosen: readonly string[] = filter[name];
    const set = (values: readonly string[]) => onChange({ ...filter, [name]: values });
    return (
      <div key={name} className="decks-filter">
        <Combobox
          key={chosen.length}
          label={FILTER_LABELS[name]}
          placeholder={chosen.length > 0 ? "Or another one" : "Any"}
          options={options[name].filter(({ value }) => !chosen.includes(value)).map(({ value, label, hint }) => ({ value, label, ...(hint && { detail: hint }) }))}
          value={null}
          onChange={(value) => value !== null && set([...chosen, value])}
        />
        {chosen.length > 0 && (
          <div className="decks-tags" role="group" aria-label={`${FILTER_LABELS[name]}, chosen`}>
            {chosen.map((value) => {
              const label = options[name].find((option) => option.value === value)?.label ?? value;
              return <button key={value} type="button" className="chip chip--on" aria-label={`Remove ${label}`} onClick={() => set(chosen.filter((one) => one !== value))}><span>{label}</span><Icon name="close" /></button>;
            })}
          </div>
        )}
      </div>
    );
  };
  return (
    <Dialog
      open={open}
      onClose={onClose}
      title="Filters"
      actions={
        <>
          <Button onClick={() => onChange(resetFilters(filter))}>Clear</Button>
          <Button look="main" onClick={onClose}>Show {found.toLocaleString("en-US")} {found === 1 ? "card" : "cards"}</Button>
        </>
      }
    >
      <div className="decks-filters">
        {LISTS.slice(0, FIRST_FILTERS).map(field)}
        {RANGES.map(({ name, max, step }) => (
          <RangeField key={name} label={FILTER_LABELS[name]} min={0} max={max} step={step} value={{ from: filter[name].min ?? null, to: filter[name].max ?? null }} onChange={({ from, to }) => onChange({ ...filter, [name]: rangeOf(from, to) })} />
        ))}
        {LISTS.slice(FIRST_FILTERS).map(field)}
      </div>
    </Dialog>
  );
}

const rangeOf = (from: number | null, to: number | null): Range => ({ ...(from !== null && { min: from }), ...(to !== null && { max: to }) });
