import "./cards.css";

import { type ReactNode, useMemo, useState } from "react";

import { messageOf } from "../../api/errors";
import { cardAddress, cardPicture } from "../../data/addresses";
import { stacksOfCard, stacksOfPrinting, summarise } from "../../data/copies";
import { useUndoEntry } from "../../data/lastUndo";
import { idOfPrinting, type Library, printingName } from "../../data/library";
import { useOwnedLibrary } from "../../data/openLibrary";
import { evaluate, type Result, rowPrice, SORT_LABELS, sortBy, type SortKey } from "../../data/query/evaluate";
import { activeFilters, clearFilter, type Filter, FILTER_LABELS, filterOptions, resetFilters } from "../../data/query/filter";
import { Button, ButtonLink } from "../../ui/Button";
import { CardTile } from "../../ui/CardTile";
import { Chips, FilterChip, MenuChip } from "../../ui/Chip";
import { SearchInput } from "../../ui/Field";
import { CountLabel, Figures } from "../../ui/Figures";
import { Icon } from "../../ui/Icon";
import { Bone, LoadingWall } from "../../ui/Loading";
import { MenuButton } from "../../ui/Menu";
import { Note } from "../../ui/Note";
import { Empty, Page } from "../../ui/Page";
import { Segmented } from "../../ui/Segmented";
import { VirtualWall } from "../../ui/Virtual";
import { FilterDialog, type ListFilter } from "./FilterDialog";
import { type CardsQuestion, type CardsView, useCardsQuestion } from "./question";

/** The filters with a chip of their own. Any other that is set gets one as well. */
const CHIPS: ListFilter[] = ["sets", "rarities", "storages", "languages"];
const OWNED: Record<Filter["owned"], string> = { owned: "Owned", all: "All cards", missing: "Not owned" };

/** The collection as pictures. The pattern for a page with cards: see docs/Architecture.md, "A page with data". */
export function Component() {
  const { library, error, pricesError, retry, open, isOld } = useOwnedLibrary(["open", "all"]);
  const { question, search, setFilter, setView, setSort } = useCardsQuestion();
  const { filter, view, sort, serverHits, typed } = question;
  const [choosing, setChoosing] = useState<ListFilter>();
  const undo = useUndoEntry();
  const result = useMemo(() => library && evaluate(library, { filter, sort, view, serverHits }), [library, filter, sort, view, serverHits]);

  if (error) {
    return (
      <Page title="Collection">
        <Empty icon="warning" title="Your cards could not be loaded" action={<Button look="main" onClick={retry}>Try again</Button>}>Nothing is lost. {messageOf(error)}</Empty>
      </Page>
    );
  }
  if (!library || !result) {
    return (
      <Page title="Collection" actions={<Bone className="cards-top-bone" />}>
        <Bone className="cards-bar-bone" />
        <LoadingWall label="Loading your cards" />
      </Page>
    );
  }

  const { totals } = result;
  const views: { value: CardsView; label: ReactNode }[] = [
    { value: "cards", label: <CountLabel number={totals.cards} what="card" /> },
    { value: "printings", label: <CountLabel number={totals.printings} what="printing" /> },
  ];
  return (
    <Page
      isOld={isOld}
      title="Collection"
      actions={
        <div className="cards-top">
          <Figures totals={totals} />
          <Segmented label="Show" value={view} onChange={setView} options={views} />
        </div>
      }
    >
      {pricesError && <Note kind="warn" action={<Button small onClick={retry}>Try again</Button>}>The prices could not be loaded. {messageOf(pricesError)}</Note>}
      <div className="cards-bar">
        <SearchInput label="Search" value={typed} onChange={search} />
        <Chips label="Filters">
          <MenuChip
            label="Cards"
            on={filter.owned !== "all"}
            entries={(Object.keys(OWNED) as Filter["owned"][]).map((owned) => ({ label: OWNED[owned], checked: filter.owned === owned, onSelect: () => setFilter({ ...filter, owned }) }))}
          >
            {OWNED[filter.owned]}
          </MenuChip>
          <FilterChips library={library} filter={filter} onOpen={setChoosing} onChange={setFilter} />
        </Chips>
        <MenuButton
          label={`Sort: ${SORT_LABELS[sort.key]}`}
          entries={[
            ...(Object.keys(SORT_LABELS) as SortKey[])
              .filter((name) => name !== "relevance" || filter.text.trim())
              .map((name) => ({ label: SORT_LABELS[name], checked: name === sort.key, onSelect: () => setSort(sortBy(name)) })),
            "line",
            { label: "Reversed", checked: sort.descending !== sortBy(sort.key).descending, onSelect: () => setSort({ ...sort, descending: !sort.descending }) },
          ]}
        >
          <Icon name="sort" />
          <span className="cards-sort">{SORT_LABELS[sort.key]}</span>
        </MenuButton>
        <MenuButton label="More" entries={[undo]} />
      </div>
      {totals.rows > 0
        ? <CardsWall library={library} result={result} view={view} />
        : <NothingThere question={question} hasCollection={open.file !== null || open.from === "all"} hasCopies={library.stacks.printing.length > 0} onFilter={setFilter} onSearch={search} />}
      <FilterDialog name={choosing} library={library} filter={filter} onChange={setFilter} onClose={() => setChoosing(undefined)} />
    </Page>
  );
}

function FilterChips({ library, filter, onOpen, onChange }: { library: Library; filter: Filter; onOpen: (name: ListFilter) => void; onChange: (filter: Filter) => void }) {
  const active = activeFilters(filter);
  const options = useMemo(() => filterOptions(library), [library]);
  const value = (name: ListFilter): string | undefined => {
    const [first, ...more] = filter[name];
    if (first === undefined) return undefined;
    const label = options[name].find((option) => option.value === first)?.label ?? first;
    return more.length > 0 ? `${label} +${more.length}` : label;
  };
  const isList = (name: string): name is ListFilter => name in options;
  return (
    <>
      {[...CHIPS, ...active.filter((name) => isList(name) && !CHIPS.includes(name))].filter(isList).map((name) => (
        <FilterChip key={name} label={FILTER_LABELS[name]} value={value(name)} onOpen={() => onOpen(name)} onClear={() => onChange(clearFilter(filter, name))} />
      ))}
      {active.length > 1 && <Button look="quiet" small onClick={() => onChange(resetFilters(filter))}>Clear filters</Button>}
    </>
  );
}

function CardsWall({ library, result, view }: { library: Library; result: Result; view: CardsView }) {
  const { cards, printings, rarities } = library;
  return (
    <VirtualWall
      id={`collection-${view}`}
      label={view === "cards" ? "Cards" : "Printings"}
      count={result.totals.rows}
      render={(row) => {
        const card = result.card[row]!;
        const printing = result.printing[row]!;
        const images = cards.images[card]!;
        const image = view === "printings" ? (printings.image[printing] ?? images[0]) : images[0];
        return (
          <CardTile
            key={view === "cards" ? cards.id[card] : `${cards.id[card]} ${idOfPrinting(library, printing)}`}
            name={cards.name[card]!}
            to={cardAddress(cards.id[card]!, printing < 0 ? undefined : printingName(library, printing), view === "cards" ? "card" : "printing")}
            picture={image === undefined ? undefined : cardPicture(image)}
            count={result.copies[row]!}
            price={rowPrice(library, result, row)}
            copies={summarise(library, view === "cards" ? stacksOfCard(library, card) : stacksOfPrinting(library, printing))}
            first={row < 14}
            {...(view === "printings" && { code: printings.code[printing]!, rarity: rarities[printings.rarity[printing]!]! })}
          />
        );
      }}
    />
  );
}

/** Says why the list is empty, and leads out of it. */
function NothingThere({ question, hasCollection, hasCopies, onFilter, onSearch }: { question: CardsQuestion; hasCollection: boolean; hasCopies: boolean; onFilter: (filter: Filter) => void; onSearch: (text: string) => void }) {
  const { filter } = question;
  const searches = filter.text.trim() !== "";
  const filters = activeFilters(filter).length > 0;
  if (!searches && !filters && filter.owned === "owned" && !hasCopies) {
    return (
      <Empty icon="cards" title={hasCollection ? "No cards yet" : "No collection yet"} action={<ButtonLink look="main" to={hasCollection ? "/scan" : "/settings"}>{hasCollection ? "Add cards" : "Create one"}</ButtonLink>}>
        {hasCollection ? "Scan them, add them by hand or import a list." : "Cards you own are kept in a collection."}
      </Empty>
    );
  }
  return (
    <Empty
      icon="search"
      title={searches ? "No card matches the search" : "No card matches"}
      action={
        <div className="chips">
          {filter.owned !== "all" && <Button look="main" onClick={() => onFilter({ ...filter, owned: "all" })}>Look in all cards</Button>}
          {filters && <Button onClick={() => onFilter(resetFilters(filter))}>Clear filters</Button>}
          {searches && <Button onClick={() => onSearch("")}>Clear search</Button>}
        </div>
      }
    />
  );
}
