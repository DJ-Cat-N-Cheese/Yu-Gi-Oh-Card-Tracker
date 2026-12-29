import "./cards.css";

import { useQuery } from "@tanstack/react-query";
import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";

import { api, take } from "../../api/client";
import { messageOf } from "../../api/errors";
import { cardAddress } from "../../data/addresses";
import { useBatches } from "../../data/batches";
import { useChoice } from "../../data/choice";
import { sharedCode, stacksOfCard, stacksOfPrinting, summarise } from "../../data/copies";
import { factsOf } from "../../data/facts";
import { lastChangesQuery } from "../../data/history";
import { useUndoEntry } from "../../data/lastUndo";
import { type Library, printingName } from "../../data/library";
import { type Target, useMove } from "../../data/move";
import { useOtherCollection } from "../../data/openCollection";
import { useOwnedLibrary } from "../../data/openLibrary";
import { usePreferences, useRememberChoice } from "../../data/preferences";
import { COLLECTION_SORTS, evaluate, type Result, rowPrice, SORT_LABELS, sortBy, type View } from "../../data/query/evaluate";
import { activeFilters, type Filter, resetFilters } from "../../data/query/filter";
import { fileNow } from "../../data/renames";
import { overviewQuery, rowPicture } from "../../data/rowPicture";
import { Button, ButtonLink } from "../../ui/Button";
import { CardLines, type RowParts } from "../../ui/CardLines";
import { CardTile } from "../../ui/CardTile";
import { Chips, MenuChip } from "../../ui/Chip";
import { SearchInput } from "../../ui/Field";
import { Waiting } from "../../ui/Dialog";
import { CountLabel, counted, Figures } from "../../ui/Figures";
import type { ListFilter } from "../../ui/filters/FilterDialog";
import { useFilters } from "../../ui/filters/useFilters";
import { Icon } from "../../ui/Icon";
import { Bone, LoadingWall } from "../../ui/Loading";
import { loadLater } from "../../ui/loadLater";
import { MenuButton } from "../../ui/Menu";
import { PlacesOf } from "../../ui/PlacesOf";
import { reloadPage } from "../../ui/reloadPage";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { PartsSaved } from "../../ui/PartsSaved";
import { Note } from "../../ui/Note";
import { Empty, Page } from "../../ui/Page";
import { say } from "../../ui/say";
import { SampleButton } from "../../ui/SampleButton";
import { Segmented } from "../../ui/Segmented";
import { SelectionBar } from "../../ui/SelectionBar";
import { useMedia } from "../../ui/useMedia";
import { useWallSize, VirtualWall } from "../../ui/Virtual";
import { CardSummaries } from "../../ui/summary/CardSummaries";
import { collectionWindows } from "./collectionTasks";
import { type CardsQuestion, type CardsView, useCardsQuestion } from "./question";
import { copiesPicked, NOTHING, outsideWords, type Picked, picksIn, putBack, removeOperations, rowKey, stacksByKey, stacksByRow, ticked, tickOf, withoutSaved } from "./selection";

/** The filters with a chip of their own. Any other that is set gets one as well. */
const CHIPS: ListFilter[] = ["sets", "rarities", "storages", "languages"];
const OWNED: Record<Filter["owned"], string> = { owned: "Owned", all: "All cards", missing: "Not owned" };

/** Windows and the export are loaded when they are used. */
const windows = loadLater(() => import("./windows"));

/** The collection as pictures or lines. The pattern for a page with cards: see docs/Architecture.md, "A page with data". */
export function Component() {
  const { library, error, pricesError, retry, open, isOld } = useOwnedLibrary(["open", "all"]);
  const { question, search, setFilter, setView, setSort } = useCardsQuestion();
  const { filter, view, sort, serverHits, typed } = question;
  const [window_, setWindow] = useState<"breakdown" | "move" | "change" | "remove" | "picked">();
  // It stays through searches, filters and views, and goes with another collection. undefined: not selecting.
  const [selection, setPicked] = useState<Picked>();
  const picked = open.file ? selection : undefined; // all collections together are only for looking
  useOtherCollection(open.file, () => {
    setPicked(undefined);
    setWindow((now) => (now === "breakdown" ? now : undefined));
  });
  const [isCreating, setIsCreating] = useState(false);
  const creating = collectionWindows.useLater(isCreating);
  const undo = useUndoEntry();
  const choices = usePreferences()?.cards;
  const remember = useRememberChoice();
  const overview = useQuery(overviewQuery).data;
  const { module: more, failed } = windows.useWindows(window_ !== undefined);
  const asList = choices?.look === "list";
  const [factsInList, setFactsInList] = useChoice("cards.facts_list", useMedia("(min-width: 1400px)")); // where they have a column
  const [isSmall, setSmall] = useWallSize();
  const hasSizes = useMedia("(min-width: 700px)"); // a phone has three in a row either way
  const [factsOnTiles, setFactsOnTiles] = useChoice("cards.facts_tiles", false);
  const showFacts = asList ? factsInList : factsOnTiles;
  const rowView: View = asList && view === "printings" ? "stacks" : view;
  const changes = useQuery({ ...lastChangesQuery(open.file ?? ""), enabled: Boolean(open.file) && sort.key === "changed" });
  const lastChanges = changes.data;
  const waits = changes.isPending && changes.isEnabled; // else the cards would jump
  const result = useMemo(() => (library && !waits ? evaluate(library, { filter, sort, view: rowView, serverHits, lastChanges, places: true }) : undefined), [library, filter, sort, rowView, serverHits, lastChanges, waits]);
  const needsStacks = picked !== undefined || window_ === "breakdown";
  const inStacks = useMemo(() => (needsStacks && library ? evaluate(library, { filter, sort, view: "stacks", serverHits, places: true }) : undefined), [needsStacks, library, filter, sort, serverHits]);
  const isSelecting = picked !== undefined;
  const byKey = useMemo(() => (library && isSelecting ? stacksByKey(library) : new Map<string, number>()), [library, isSelecting]);
  const byRow = useMemo(() => (library && isSelecting && inStacks ? stacksByRow(library, rowView, inStacks) : new Map<string, number[]>()), [library, isSelecting, inStacks, rowView]);
  const shownStacks = useMemo(() => new Set([...byRow.values()].flat()), [byRow]);
  const picks = useMemo(() => (library && picked ? picksIn(library, byKey, picked) : []), [library, picked, byKey]);
  const count = copiesPicked(picks);
  const hidden = copiesPicked(picks.filter(({ stack }) => !shownStacks.has(stack)));
  const file = open.file;
  const byCard = view === "cards";
  const filters = useFilters({ library, filter, onChange: setFilter, own: CHIPS, rows: result ? counted(byCard ? result.totals.cards : result.totals.printings, byCard ? "card" : "printing") : "" });
  const move = useMove();
  const openNow = useRef(file);
  useEffect(() => { openNow.current = file; }, [file]);
  /** For an answer, which can come when another collection is open: equal copies there have the same names. */
  const setPickedOf = (saved: string, change: (now: Picked | undefined) => Picked | undefined) => { if (fileNow(saved) === openNow.current) setPicked(change); };
  const saves = useBatches();
  // What an own change does to the selected copies is not said as news.
  const gone = picked && saves.waiting === 0 && move.waiting === 0 ? [...picked.values()].reduce((sum, copies) => sum + copies, 0) - count : 0;
  const removeChosen = (shownOnly = false) => {
    if (!library || !file) return;
    const some = shownOnly ? picks.filter(({ stack }) => shownStacks.has(stack)) : picks;
    const number = copiesPicked(some);
    const done = withoutSaved(library, some);
    setWindow(undefined);
    saves.add({
      file, operations: removeOperations(library, some), text: `${counted(number, "copy")} removed`,
      same: { kind: `removed from ${file}`, count: number, all: (all) => `${counted(all, "copy")} removed` },
      onDone: () => setPickedOf(file, done),
    });
  };

  /**
   * They show at their new place at once. So they are set aside until the answer: of a stack that moves in part, nobody
   * can take the rest for them. If they do not move after all, they are selected as before.
   */
  const moveChosen = (target: Target) => {
    if (!library || !file) return;
    const copies = new Map(picks.map((one) => [one.stack, one.copies]));
    const [back, done] = [putBack(library, picks), withoutSaved(library, picks)];
    setPicked(NOTHING);
    move.move(library, [...copies.keys()], target, (stack) => copies.get(stack)!, {
      // Set them aside again before retrying a refusal. A lost reply never selects what stayed behind.
      onRefusal: (refused) => setPickedOf(file, refused ? back : done),
    });
  };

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
        <LoadingWall label="Loading your cards" code={view === "printings"} />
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
    const key = `${rowKey(library, rowView, card, printing, stack)}${file || stack < 0 ? "" : ` ${stack}`}`; // two collections can have the same copies
    return {
      key,
      name: cards.name[card]!,
      to: cardAddress(cards.id[card]!, printing < 0 ? undefined : printingName(library, printing), isCard ? "card" : "printing"),
      picture: rowPicture(library, overview, card, printing, stacks, { asCard: isCard, ownScans: choices?.scans ?? false }),
      stacks,
      nearMint,
      showPrices,
      facts: showFacts ? factsOf(library, card) : undefined,
      leads: Boolean(file), // the storages of the open collection
      select: picked && result.copies[row]! > 0 ? {
        ...tickOf(library, picked, byRow.get(key) ?? []),
        onChange: (on) => setPicked((before) => before && ticked(library, before, byRow.get(key) ?? [], on)),
      } : undefined,
    };
  };
  const setLook = (look: "tiles" | "list") => remember({ cards: { look } });
  /** What this search shows, together with what is selected already. */
  const pickAll = () => setPicked((before) => before && ticked(library, before, [...shownStacks], true));
  const save = (format: "csv" | "json") => {
    const stacks = evaluate(library, { filter, sort, view: "stacks", serverHits, places: true });
    const name = (file ?? "All collections").replace(/\.json$/, "");
    // What was paid, the artwork and the storages are not on the page: they are asked for now.
    const stored = file ? take(api.GET("/api/v1/collections/{filename}", { params: { path: { filename: file } } })) : Promise.resolve(undefined);
    void import("./exportList").then(
      async ({ asCsv, exportLines, saveFile }) => {
        try {
          const lines = exportLines(library, stacks, await stored);
          saveFile(`${name}.${format}`, format === "csv" ? asCsv(lines) : JSON.stringify(lines, null, 2), format === "csv" ? "text/csv" : "application/json");
        } catch (problem) {
          say(`${name} was not exported. ${messageOf(problem)}`, { bad: true, action: { label: "Try again", run: () => save(format) } });
        }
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
      isOld={isOld}
      title="Collection"
      actions={
        <div className="cards-top">
          <Figures totals={totals} showValue={showPrices} onOpen={() => setWindow("breakdown")} />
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
          {filters.chips}
        </Chips>
        <MenuButton
          label={`Sort: ${SORT_LABELS[sort.key]}`}
          entries={[
            ...COLLECTION_SORTS
              .filter((name) => (name !== "relevance" || filter.text.trim()) && (name !== "changed" || file))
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
            { label: "Pictures", icon: "tiles", checked: !asList && !isSmall, onSelect: () => { setLook("tiles"); setSmall(false); } },
            ...(hasSizes ? [{ label: "Small pictures", icon: "sets" as const, checked: !asList && isSmall, onSelect: () => { setLook("tiles"); setSmall(true); } }] : []),
            { label: "List", icon: "list", checked: asList, onSelect: () => setLook("list") },
            "line",
            { label: "My scans", hint: view === "cards" ? "With printings only" : "Instead of catalog pictures", icon: "camera", checked: choices?.scans ?? false, onSelect: () => remember({ cards: { scans: !choices?.scans } }) },
            { label: "Prices and value", icon: "value", checked: showPrices, onSelect: () => remember({ cards: { prices: !showPrices } }) },
            { label: "Type, race and level", icon: "cards", checked: showFacts, onSelect: () => (asList ? setFactsInList : setFactsOnTiles)(!showFacts) },
            { label: "Mark Near Mint too", icon: "check", checked: nearMint, onSelect: () => remember({ cards: { near_mint: !nearMint } }) },
          ]}
        />
        <MenuButton
          label="More"
          entries={[
            undo,
            { label: picked ? "Stop selecting" : "Select several", icon: "check", ...(!file && { hint: "Open one collection for this" }), disabled: !file, onSelect: () => setPicked(picked ? undefined : NOTHING) },
            "line",
            { label: "Export as CSV", hint: "What is shown", icon: "download", onSelect: () => save("csv") },
            { label: "Export as JSON", hint: "What is shown", icon: "download", onSelect: () => save("json") },
          ]}
        />
      </div>
      {totals.rows > 0
        ? <CardSummaries library={library} prices={showPrices}>{asList ? <CardLines library={library} result={result} parts={parts} /> : <CardsWall library={library} result={result} parts={parts} />}</CardSummaries>
        : <NothingThere question={question} hasCollection={open.file !== null || open.from === "all"} hasCopies={library.stacks.printing.length > 0} onCreate={() => setIsCreating(true)} onFilter={setFilter} onSearch={search} />}
      {isCreating && (creating.module ? <creating.module.CollectionWindow task="new" file={null} onClose={() => setIsCreating(false)} /> : <Waiting title="New collection" failed={creating.failed} onClose={() => setIsCreating(false)} />)}
      <NotSavedNote change={saves} />
      <NotSavedNote change={move} />
      <PartsSaved progress={saves.progress ?? move.progress} />
      {picked && (
        <>
          <SelectionBar
            count={count}
            unit="copy"
            note={outsideWords(hidden, gone)}
            onOpen={() => setWindow("picked")}
            onClear={() => setPicked(NOTHING)}
            hint={gone > 0 ? "The selected copies are gone" : "Tap cards to select them"}
            start={<><Button small look="quiet" onClick={pickAll}>Select all</Button><Button small look="quiet" onClick={() => setPicked(undefined)}>Done</Button></>}
          >
            <Button small look="quiet" onClick={pickAll}>Select all</Button>
            <Button small busy={saves.waiting > 0 || move.waiting > 0} onClick={() => setWindow("change")}>Change</Button>
            <Button small look="main" busy={saves.waiting > 0} onClick={() => setWindow("move")}>Move</Button>
            <Button small busy={saves.waiting > 0 || move.waiting > 0} onClick={() => (hidden > 0 ? setWindow("remove") : removeChosen())}>Remove</Button>
          </SelectionBar>
        </>
      )}
      {filters.dialogs}
      {failed && window_ && <Note kind="bad" action={<Button small onClick={reloadPage}>Reload the page</Button>}>This window could not be loaded.</Note>}
      {more && (
        <>
          <more.Breakdown open={window_ === "breakdown"} library={library} stacks={inStacks} filter={filter} onFilter={setFilter} onClose={() => setWindow(undefined)} />
          {file && (
            <>
              <more.MoveDialog
                open={window_ === "move"}
                library={library}
                stacks={picks.map(({ stack }) => stack)}
                copies={count}
                note={hidden > 0 && <more.HiddenNote hidden={hidden} of={count} />}
                onClose={() => setWindow(undefined)}
                onMove={(target) => {
                  setWindow(undefined);
                  moveChosen(target);
                }}
              />
              <more.ChangeWindow
                open={window_ === "change"}
                library={library}
                picks={picks}
                hidden={hidden}
                onClose={() => setWindow(undefined)}
                onChange={(operations, text) => {
                  setWindow(undefined);
                  const done = withoutSaved(library, picks);
                  saves.add({ file, operations, text, onDone: () => setPickedOf(file, done) });
                }}
              />
              <more.RemoveWindow open={window_ === "remove"} picks={picks} hidden={hidden} onClose={() => setWindow(undefined)} onRemove={removeChosen} />
              <more.PickedWindow
                open={window_ === "picked"}
                library={library}
                picked={picked ?? NOTHING}
                byKey={byKey}
                shown={shownStacks}
                copies={count}
                gone={gone}
                onPick={(change) => setPicked((before) => before && change(before))}
                onClose={() => setWindow(undefined)}
                onClear={() => {
                  setPicked(NOTHING);
                  setWindow(undefined);
                }}
              />
            </>
          )}
        </>
      )}
    </Page>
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
        const { key, name, to, picture, stacks, select, nearMint, showPrices, facts, leads } = parts(row);
        return (
          <CardTile
            key={key}
            name={name}
            to={to}
            picture={picture.address}
            scans={picture.scans}
            select={select}
            facts={facts}
            place={leads && <PlacesOf library={library} stacks={stacks} name={name} small />}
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
function NothingThere({ question, hasCollection, hasCopies, onCreate, onFilter, onSearch }: { question: CardsQuestion; onCreate: () => void; hasCollection: boolean; hasCopies: boolean; onFilter: (filter: Filter) => void; onSearch: (text: string) => void }) {
  const { filter } = question;
  const searches = filter.text.trim() !== "";
  const filters = activeFilters(filter).length > 0;
  if (!searches && !filters && filter.owned === "owned" && !hasCopies) {
    return (
      <Empty icon="cards" title={hasCollection ? "No cards yet" : "No collection yet"} action={hasCollection ? <ButtonLink look="main" to="/scan">Add cards</ButtonLink> : <div className="chips"><Button look="main" onClick={onCreate}>Create one</Button><SampleButton /></div>}>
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
