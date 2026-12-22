import "./cards.css";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useMemo, useState } from "react";

import { api, take } from "../../api/client";
import { messageOf } from "../../api/errors";
import { cardAddress } from "../../data/addresses";
import { takeChange, useCollectionChange } from "../../data/collectionChange";
import { sharedCode, stacksOfCard, stacksOfPrinting, summarise } from "../../data/copies";
import { lastChangesQuery } from "../../data/history";
import { useUndoEntry } from "../../data/lastUndo";
import { type Library, printingName } from "../../data/library";
import { copiesIn, MOST_AT_ONCE, useMove } from "../../data/move";
import { useOpenLibrary } from "../../data/openLibrary";
import { usePreferences, useRememberChoice } from "../../data/preferences";
import { evaluate, type Result, rowPrice, SORT_LABELS, sortBy, type SortKey, type View } from "../../data/query/evaluate";
import { activeFilters, clearFilter, type Filter, FILTER_LABELS, resetFilters, type ResettableFilter } from "../../data/query/filter";
import { sayDone } from "../../data/undo";
import { Button, ButtonLink } from "../../ui/Button";
import { CardTile } from "../../ui/CardTile";
import { Chip, Chips, FilterChip, MenuChip } from "../../ui/Chip";
import { SearchInput } from "../../ui/Field";
import { CountLabel, counted, Figures } from "../../ui/Figures";
import { Icon } from "../../ui/Icon";
import { Bone, LoadingWall } from "../../ui/Loading";
import { loadLater } from "../../ui/loadLater";
import { LargePicture } from "../../ui/LargePicture";
import { MenuButton } from "../../ui/Menu";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Note } from "../../ui/Note";
import { Empty, Page } from "../../ui/Page";
import { say } from "../../ui/say";
import { Segmented } from "../../ui/Segmented";
import { SelectionBar } from "../../ui/SelectionBar";
import { VirtualWall } from "../../ui/Virtual";
import { CardsList } from "./CardsList";
import type { ListFilter } from "./FilterDialog";
import { filterWords } from "./filterWords";
import { overviewQuery, type RowPicture, rowPicture } from "./pictures";
import { type CardsQuestion, type CardsView, useCardsQuestion } from "./question";
import { chosenStacks, removeOperations, rowKey } from "./selection";

/** The filters with a chip of their own. Any other that is set gets one as well. */
const CHIPS: ListFilter[] = ["sets", "rarities", "storages", "languages"];
const OWNED: Record<Filter["owned"], string> = { owned: "Owned", all: "All cards", missing: "Not owned" };

/** Windows and the export are loaded when they are used. */
const windows = loadLater(() => import("./windows"));

/** What one row shows, as a picture or as a line. */
export interface RowParts {
  key: string;
  name: string;
  to: string;
  picture: RowPicture;
  /** The copies behind it. */
  stacks: readonly number[];
  select: { checked: boolean; onChange: (checked: boolean) => void } | undefined;
  nearMint: boolean;
  showPrices: boolean;
}

/** The collection as pictures or lines. The pattern for a page with cards: see docs/Architecture.md, "A page with data". */
export function Component() {
  const { library, error, pricesError, retry, open } = useOpenLibrary();
  const { question, search, setFilter, setView, setSort } = useCardsQuestion();
  const { filter, view, sort, serverHits, typed } = question;
  const [choosing, setChoosing] = useState<ListFilter>();
  const [window_, setWindow] = useState<"filters" | "breakdown" | "move">();
  const [picked, setPicked] = useState<ReadonlySet<string>>(); // undefined: not selecting
  const undo = useUndoEntry();
  const client = useQueryClient();
  const choices = usePreferences()?.cards;
  const remember = useRememberChoice();
  const overview = useQuery(overviewQuery).data;
  const { module: more, failed } = windows.useLater(choosing !== undefined || window_ !== undefined);
  const asList = choices?.look === "list";
  const rowView: View = asList && view === "printings" ? "stacks" : view;
  const changes = useQuery({ ...lastChangesQuery(open.file ?? ""), enabled: Boolean(open.file) && sort.key === "changed" });
  const lastChanges = changes.data;
  const waits = changes.isPending && changes.isEnabled; // else the cards would jump
  const result = useMemo(() => (library && !waits ? evaluate(library, { filter, sort, view: rowView, serverHits, lastChanges }) : undefined), [library, filter, sort, rowView, serverHits, lastChanges, waits]);
  const needsStacks = picked !== undefined || window_ === "breakdown";
  const inStacks = useMemo(() => (needsStacks && library ? evaluate(library, { filter, sort, view: "stacks", serverHits }) : undefined), [needsStacks, library, filter, sort, serverHits]);
  const chosen = useMemo(() => (library && picked && inStacks ? chosenStacks(library, rowView, inStacks, picked) : []), [library, picked, inStacks, rowView]);
  const file = open.file;
  const move = useMove(file ?? undefined);
  const remove = useCollectionChange<{ library: Library; stacks: number[] }>({
    send: ({ library: seen, stacks }, once) =>
      takeChange(take(api.POST("/api/v1/collections/{filename}/batch", {
        params: { path: { filename: file ?? "" }, query: { response: "summary" } },
        body: { operations: removeOperations(seen, stacks), description: `Remove ${counted(copiesIn(seen, stacks), "copy")}` },
        headers: once,
      }))),
    onSaved: (saved, { library: seen, stacks }) => {
      const count = copiesIn(seen, stacks);
      setPicked(new Set());
      sayDone(client, `${counted(count, "copy")} removed`, saved, { kind: "removed", count, all: (all) => `${counted(all, "copy")} removed` });
    },
  });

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
  const { cards } = library;
  const nearMint = choices?.near_mint ?? false;
  const showPrices = choices?.prices ?? true;
  const parts = (row: number): RowParts => {
    const [card, printing, stack] = [result.card[row]!, result.printing[row]!, result.stack[row]!];
    const isCard = rowView === "cards";
    const stacks = isCard ? stacksOfCard(library, card) : stack >= 0 ? [stack] : [...stacksOfPrinting(library, printing)];
    const key = rowKey(library, rowView, card, printing, stack);
    return {
      key,
      name: cards.name[card]!,
      to: cardAddress(cards.id[card]!, printing < 0 ? undefined : printingName(library, printing), isCard ? "card" : "printing"),
      picture: rowPicture(library, overview, card, printing, stacks, { asCard: isCard, ownScans: choices?.scans ?? false }),
      stacks,
      nearMint,
      showPrices,
      select: picked && result.copies[row]! > 0 ? {
        checked: picked.has(key),
        onChange: (checked) => setPicked((before) => {
          const next = new Set(before);
          if (checked) next.add(key);
          else next.delete(key);
          return next;
        }),
      } : undefined,
    };
  };
  const setLook = (look: "tiles" | "list") => {
    setPicked((before) => before && new Set()); // a line is not the same as a picture
    remember({ cards: { look } });
  };
  const changeView = (next: CardsView) => {
    setPicked((before) => before && new Set());
    setView(next);
  };
  const pickAll = () => setPicked(new Set(Array.from({ length: totals.rows }, (_, row) => row).filter((row) => result.copies[row]! > 0).map((row) => rowKey(library, rowView, result.card[row]!, result.printing[row]!, result.stack[row]!))));
  const save = (format: "csv" | "json") => {
    const stacks = evaluate(library, { filter, sort, view: "stacks", serverHits });
    void import("./exportList").then(
      ({ asCsv, exportLines, saveFile }) => {
        const lines = exportLines(library, stacks);
        const name = (file ?? "cards.json").replace(/\.json$/, "");
        saveFile(`${name}.${format}`, format === "csv" ? asCsv(lines) : JSON.stringify(lines, null, 2), format === "csv" ? "text/csv" : "application/json");
      },
      () => say("The export could not be loaded. Reload the page.", { bad: true }),
    );
  };
  const views: { value: CardsView; label: ReactNode }[] = [
    { value: "cards", label: <CountLabel number={totals.cards} what="card" /> },
    { value: "printings", label: <CountLabel number={totals.printings} what="printing" /> },
  ];
  return (
    <Page
      title="Collection"
      actions={
        <div className="cards-top">
          <Figures totals={totals} showValue={showPrices} onOpen={() => setWindow("breakdown")} />
          <Segmented label="Show" value={view} onChange={changeView} options={views} />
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
          <FilterChips library={library} filter={filter} onOpen={(name) => (name === "all" ? setWindow("filters") : setChoosing(name))} onChange={setFilter} />
          <Chip on={false} icon="filter" onChange={() => setWindow("filters")}>More filters</Chip>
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
        <MenuButton
          label="What is shown"
          icon="eye"
          entries={[
            { label: "Pictures", icon: "tiles", checked: !asList, onSelect: () => setLook("tiles") },
            { label: "List", icon: "list", checked: asList, onSelect: () => setLook("list") },
            "line",
            { label: "My scans", hint: view === "cards" ? "With printings only" : "Instead of catalog pictures", icon: "camera", checked: choices?.scans ?? false, onSelect: () => remember({ cards: { scans: !choices?.scans } }) },
            { label: "Prices and value", icon: "value", checked: showPrices, onSelect: () => remember({ cards: { prices: !showPrices } }) },
            { label: "Mark Near Mint too", icon: "check", checked: nearMint, onSelect: () => remember({ cards: { near_mint: !nearMint } }) },
          ]}
        />
        <MenuButton
          label="More"
          entries={[
            undo,
            { label: picked ? "Stop selecting" : "Select several", icon: "check", disabled: file === null, onSelect: () => setPicked(picked ? undefined : new Set()) },
            "line",
            { label: "Export as CSV", hint: "What is shown", icon: "download", onSelect: () => save("csv") },
            { label: "Export as JSON", hint: "What is shown", icon: "download", onSelect: () => save("json") },
          ]}
        />
      </div>
      {totals.rows > 0
        ? <LargePicture>{asList ? <CardsList library={library} result={result} parts={parts} /> : <CardsWall library={library} result={result} parts={parts} />}</LargePicture>
        : <NothingThere question={question} hasCollection={open.file !== null} hasCopies={library.stacks.printing.length > 0} onFilter={setFilter} onSearch={search} />}
      <NotSavedNote change={remove} />
      <NotSavedNote change={move} />
      {picked && (
        <>
          <SelectionBar
            count={copiesIn(library, chosen)}
            unit="copy"
            onClear={() => setPicked(new Set())}
            hint="Tap cards to select them"
            start={<><Button small look="quiet" onClick={pickAll}>Select all</Button><Button small look="quiet" onClick={() => setPicked(undefined)}>Done</Button></>}
          >
            <Button small look="quiet" onClick={pickAll}>Select all</Button>
            <Button small look="main" onClick={() => setWindow("move")}>Move</Button>
            <Button
              small
              busy={remove.busy}
              onClick={() => (chosen.length > MOST_AT_ONCE
                ? say(`At most ${MOST_AT_ONCE.toLocaleString("en-US")} kinds of copies can be removed in one step. Filter the list first.`, { bad: true })
                : remove.run({ library, stacks: chosen }))}
            >
              Remove
            </Button>
          </SelectionBar>
        </>
      )}
      {failed && (choosing || window_) && <Note kind="bad" action={<Button small onClick={() => window.location.reload()}>Reload the page</Button>}>This window could not be loaded.</Note>}
      {more && (
        <>
          <more.FilterDialog name={choosing} library={library} filter={filter} onChange={setFilter} onClose={() => setChoosing(undefined)} />
          <more.FilterPanel open={window_ === "filters"} library={library} filter={filter} rows={counted(view === "cards" ? totals.cards : totals.printings, view === "cards" ? "card" : "printing")} onChange={setFilter} onClose={() => setWindow(undefined)} />
          <more.Breakdown open={window_ === "breakdown"} library={library} stacks={inStacks} filter={filter} onFilter={setFilter} onClose={() => setWindow(undefined)} />
          {file && (
            <more.MoveDialog
              open={window_ === "move"}
              library={library}
              stacks={chosen}
              onClose={() => setWindow(undefined)}
              onMove={(target) => {
                move.move(library, chosen, target);
                setWindow(undefined);
                setPicked(new Set());
              }}
            />
          )}
        </>
      )}
    </Page>
  );
}

function FilterChips({ library, filter, onOpen, onChange }: { library: Library; filter: Filter; onOpen: (name: ListFilter | "all") => void; onChange: (filter: Filter) => void }) {
  const active = activeFilters(filter);
  const isList = (name: ResettableFilter): name is ListFilter => Array.isArray(filter[name]);
  return (
    <>
      {[...CHIPS, ...active.filter((name) => !(CHIPS as string[]).includes(name))].map((name) => (
        <FilterChip
          key={name}
          label={FILTER_LABELS[name]}
          value={active.includes(name) ? filterWords(library, filter, name) : undefined}
          onOpen={() => onOpen(isList(name) ? name : "all")}
          onClear={() => onChange(clearFilter(filter, name))}
        />
      ))}
      {active.length > 1 && <Button look="quiet" small onClick={() => onChange(resetFilters(filter))}>Clear filters</Button>}
    </>
  );
}

function CardsWall({ library, result, parts }: { library: Library; result: Result; parts: (row: number) => RowParts }) {
  const { printings, rarities } = library;
  return (
    <VirtualWall
      id={`collection-${result.view}`}
      label={result.view === "cards" ? "Cards" : "Printings"}
      count={result.totals.rows}
      render={(row) => {
        const printing = result.printing[row]!;
        const { key, name, to, picture, stacks, select, nearMint, showPrices } = parts(row);
        return (
          <CardTile
            key={key}
            name={name}
            to={to}
            picture={picture.address}
            scans={picture.scans}
            select={select}
            count={result.copies[row]!}
            price={rowPrice(library, result, row)}
            showPrice={showPrices}
            copies={summarise(library, stacks, nearMint)}
            first={row < 14}
            {...(result.view !== "cards" && { code: sharedCode(library, stacks) ?? printings.code[printing]!, rarity: rarities[printings.rarity[printing]!]! })}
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
