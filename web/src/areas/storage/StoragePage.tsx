import "./storage.css";

import { useQuery } from "@tanstack/react-query";
import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { useNavigate, useParams, useLocation } from "react-router";

import { messageOf } from "../../api/errors";
import { cardAddress, storageAddress } from "../../data/addresses";
import { useChoice } from "../../data/choice";
import { keyOf } from "../../data/collectionChange";
import { copyWords } from "../../data/copies";
import { lastChangesQuery } from "../../data/history";
import { useUndoEntry } from "../../data/lastUndo";
import { type Library, printingName, traitsOf } from "../../data/library";
import { copiesIn, type Place, type Target, useMove } from "../../data/move";
import { useOtherCollection } from "../../data/openCollection";
import { useOpenLibrary } from "../../data/openLibrary";
import { comparePositions, positionWords, readSection, readSlot, sectionPosition } from "../../data/positions";
import { usePreferences, useRememberChoice } from "../../data/preferences";
import { evaluate, type Result, sortBy } from "../../data/query/evaluate";
import { activeFilters } from "../../data/query/filter";
import { overviewQuery, rowPicture } from "../../data/rowPicture";
import { contentsOf, NO_CONTENTS, onlyStacks, storagesQuery, storageOf } from "../../data/storages";
import { Button, ButtonLink, IconButton } from "../../ui/Button";
import { CardLines, type RowParts } from "../../ui/CardLines";
import { Chips, MenuChip } from "../../ui/Chip";
import { Places, useDrop } from "../../ui/dnd/Places";
import { SearchInput } from "../../ui/Field";
import { counted, Figures } from "../../ui/Figures";
import type { ListFilter } from "../../ui/filters/FilterDialog";
import { useFilters } from "../../ui/filters/useFilters";
import { Icon } from "../../ui/Icon";
import { Bone, LoadingWall } from "../../ui/Loading";
import { loadLater } from "../../ui/loadLater";
import { MenuAt, MenuButton, type MenuEntry } from "../../ui/Menu";
import { reloadPage } from "../../ui/reloadPage";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Note } from "../../ui/Note";
import { Empty, Page } from "../../ui/Page";
import { PartsSaved } from "../../ui/PartsSaved";
import { RightClick } from "../../ui/RightClick";
import { say } from "../../ui/say";
import { Segmented } from "../../ui/Segmented";
import { SelectionBar } from "../../ui/SelectionBar";
import { Stepper } from "../../ui/Stepper";
import { Tabs } from "../../ui/Tabs";
import { useMedia } from "../../ui/useMedia";
import { CardSummaries } from "../../ui/summary/CardSummaries";
import { useWallSize } from "../../ui/Virtual";
import { BinderPages } from "./BinderPages";
import { binderOf, freeSlots, placeSearch, sectionsOf, slotsOf } from "./layout";
import { isNamed, startSort, STORAGE_SORT_KEYS, STORAGE_SORTS, type StorageSort, useStorageQuestion } from "./question";
import { StackWall } from "./StackWall";
import { useDeleteStorage } from "./useDeleteStorage";

const windows = loadLater(() => import("./windows"));
const OWN_FILTERS: ListFilter[] = [];
const ALL = "all";
const NONE = "none";
/** So that a section can be called "all" or "none" too. */
const tabOf = (section: string) => `=${section}`;

/** One binder or box: its pages, sections and cards. */
export function Component() {
  const { name = "" } = useParams();
  return <StorageView key={name} name={name} />;
}

function StorageView({ name }: { name: string }) {
  const { library, error, retry, open, isOld } = useOpenLibrary();
  const file = open.file ?? "";
  const storages = useQuery({ ...storagesQuery(file), enabled: file !== "" });
  const { params, put, typed, search, filter, setFilter, clear, sort: chosenSort, setSort, serverHits } = useStorageQuestion();
  const [picked, setPicked] = useState<ReadonlySet<string>>(); // undefined: not moving anything
  const [part, setPart] = useState<number>(); // of a single stack: so many copies
  const [window_, setWindow] = useState<"move" | "edit" | "delete">();
  const [asked, setAsked] = useState<{ anchor: HTMLElement; label: string; entries: MenuEntry[] }>();
  useOtherCollection(open.file, () => {
    setPicked(undefined);
    setPart(undefined);
    setWindow(undefined);
    setAsked(undefined);
  });
  const navigate = useNavigate();
  const phone = useMedia("(max-width: 699px)");
  const undo = useUndoEntry();
  const choices = usePreferences()?.cards;
  const [isSmall, setSmall] = useWallSize();
  const remember = useRememberChoice();
  const [hasSigns, setSigns] = useChoice("storage.signs", true);
  const overview = useQuery(overviewQuery).data;
  const { module: more, failed } = windows.useWindows(window_ !== undefined);
  const move = useMove();
  const remove = useDeleteStorage(() => void navigate("/storage", { replace: true }));

  const storage = storages.data?.find((one) => one.name === name);
  // Given a new name here: once the old one is back, by Undo, the page goes back to it. Each name is a new page.
  const before = (useLocation().state as { renamedFrom?: string } | null)?.renamedFrom;
  const wasThere = useRef(false);
  useEffect(() => {
    if (before === undefined || !storages.data) return;
    if (storage) wasThere.current = true;
    else if (wasThere.current && storages.data.some((one) => one.name === before)) void navigate(storageAddress(before), { replace: true });
  }, [before, storages.data, storage, navigate]);
  const binder = useMemo(() => binderOf(storage), [storage]);
  const at = params.get("at");
  const passcode = params.get("card");
  const elsewhere = params.get("from") === NONE; // the cards without a storage, to put them in here
  const asPages = binder !== undefined && params.get("look") !== "list" && !elsewhere;
  const inside = useMemo(() => (library ? [...library.stacks.printing.keys()].filter((stack) => library.stacks.quantity[stack]! > 0 && storageOf(library, stack) === name) : []), [library, name]);
  const sections = useMemo(() => (library ? sectionsOf(storage, library, inside) : []), [library, storage, inside]);
  const linkedSection = readSection(at);
  const wantedTab = params.get("section") ?? (linkedSection === undefined ? ALL : tabOf(linkedSection));
  const tab = !elsewhere && (wantedTab === NONE || sections.some((one) => tabOf(one) === wantedTab)) ? wantedTab : ALL;

  // What the list shows: the same library with only the copies of this storage, or of this section, or of none.
  const { key: sortKey, descending } = chosenSort ?? startSort(binder ? "position" : "name");
  const sort: StorageSort = { key: sortKey, descending };
  const changes = useQuery({ ...lastChangesQuery(file), enabled: file !== "" && sortKey === "changed" });
  const lastChanges = changes.data;
  const place = useMemo(() => (elsewhere ? undefined : placeSearch(filter.text, sections)), [elsewhere, filter.text, sections]);
  const result = useMemo<Result | undefined>(() => {
    if (!library) return undefined;
    const shown = onlyStacks(library, (stack) => {
      if (storageOf(library, stack) !== (elsewhere ? null : name)) return false;
      const position = library.stacks.position[stack]!;
      const section = readSection(position);
      return (tab === ALL || (tab === NONE ? section === undefined : section !== undefined && tabOf(section) === tab)) && (!place || place(position));
    });
    const found = evaluate(shown, { filter: place ? { ...filter, text: "" } : filter, sort: sortKey === "position" ? sortBy("name") : { key: sortKey, descending }, view: "stacks", serverHits: place ? undefined : serverHits, lastChanges });
    return sortKey === "position" ? byPosition(library, found, descending) : found;
  }, [library, name, elsewhere, tab, place, filter, sortKey, descending, serverHits, lastChanges]);
  const filters = useFilters({ library, filter, onChange: setFilter, own: OWN_FILTERS, rows: result ? counted(result.totals.copies, "copy") : "" });

  const named = useMemo(() => new Set(library && (at || passcode) ? inside.filter((stack) => isNamed(library, stack, at, passcode)) : []), [library, inside, at, passcode]);
  const goTo = useMemo(() => {
    const row = named.size > 0 && result ? result.stack.findIndex((stack) => named.has(stack)) : -1;
    return row < 0 ? undefined : row;
  }, [named, result]);

  // To the slot that a link named. Walls and lists go there by themselves.
  const ready = library !== undefined && storages.data !== undefined;
  useEffect(() => {
    if (ready && (at || passcode)) document.querySelector(".storage-here")?.scrollIntoView({ block: "center" });
  }, [ready, at, passcode]);

  // The button that was pressed is gone, and with it the place of the keyboard.
  const moving = picked !== undefined;
  const wasMoving = useRef(moving);
  useEffect(() => {
    if (wasMoving.current === moving) return;
    wasMoving.current = moving;
    if (document.activeElement !== document.body) return;
    document.querySelector<HTMLElement>(moving ? "#content :is(.tile, .row) :is(button, input)" : ".storage-move button")?.focus({ preventScroll: true });
  }, [moving]);

  const escEnds = picked !== undefined && window_ === undefined && asked === undefined;
  useEffect(() => {
    if (!escEnds) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !event.defaultPrevented) setPicked(undefined);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [escEnds]);

  const problem = error ?? (storages.data ? null : storages.error);
  if (problem) {
    return (
      <Page title={name}>
        <Empty icon="warning" title="This storage could not be loaded" action={<Button look="main" onClick={() => { retry(); void storages.refetch(); }}>Try again</Button>}>Nothing is lost. {messageOf(problem)}</Empty>
      </Page>
    );
  }
  if (library && open.file === null) return <NotThere name={name} />;
  if (!library || !storages.data || !result) return <Page title={name} actions={<Bone className="storage-top-bone" />}><Bone className="storage-bar-bone" /><LoadingWall code label="Loading the cards" /></Page>;
  if (!storage && inside.length === 0) return <NotThere name={name} />;

  const { stacks, cards, printings } = library;
  const collection = library.collection!;
  const kind = storage?.type === "Binder" ? "binder" : storage?.type === "Box" ? "box" : "storage";
  const stackOf = new Map(collection.entries.card_id.map((_, stack) => [keyOf(collection, stack), stack]));
  const chosen = [...(picked ?? [])].map((key) => stackOf.get(key)).filter((stack) => stack !== undefined);
  const single = chosen.length === 1 ? chosen[0] : undefined;
  const most = single === undefined ? 0 : stacks.quantity[single]!;
  const copies = part !== undefined && part < most ? part : undefined; // undefined: all of them
  const nearMint = choices?.near_mint ?? false;
  const showPrices = choices?.prices ?? true;
  const asList = choices?.look === "list";
  const nameOf = (stack: number) => cards.name[printings.card[stacks.printing[stack]!]!]!;

  const pick = (keys: ReadonlySet<string> | undefined) => {
    setPicked(keys);
    setPart(undefined);
  };
  const tick = (keys: readonly string[], on: boolean) => {
    const next = new Set(picked);
    for (const key of keys) {
      if (on) next.add(key);
      else next.delete(key);
    }
    pick(next);
  };
  /** One step, one Undo. The page stays in its mode, so that the next card can follow. */
  const send = (places: Place[], text?: string, make?: { name: string; type: "Binder" | "Box" }) => {
    move.place(library, places, text, make);
    pick(picked && new Set());
  };
  const some = copies === undefined ? {} : { copies };
  const toTarget = ({ to, position, make }: Target) => {
    // Those that are in the storage already keep their place there, unless a section was chosen.
    const going = chosen.filter((stack) => position !== undefined || storageOf(library, stack) !== to);
    const count = copies ?? copiesIn(library, going);
    const words = to === name && position !== undefined ? `Moved ${counted(count, "copy")} to ${position ? positionWords(position) : "no section"}` : undefined;
    send(going.map((stack) => ({ stack, to, position: position ?? null, ...some })), words, make && to !== null ? { name: to, type: make } : undefined);
  };
  /** Nothing tells them apart but where they are. */
  const isSameCopy = (one: number, other: number) => (["printing", "condition", "language", "firstEdition"] as const).every((what) => stacks[what][one] === stacks[what][other]);
  const { slots, without } = binder ? slotsOf(binder, library, inside) : { slots: new Map<string, number[]>(), without: [] };
  /** Into a slot. If another card is there, the owner says what is meant. */
  const toSlot = (going: number[], slot: string, anchor: HTMLElement | null, amount: { copies?: number }) => {
    const [first] = going;
    if (first === undefined || !binder) return;
    const there = (slots.get(slot) ?? []).filter((stack) => !going.includes(stack));
    const words = going.length === 1 ? `Moved ${nameOf(first)} to ${positionWords(slot)}` : undefined;
    const into = (position: string) => going.map((stack) => ({ stack, to: name, position, ...amount }));
    if (there.length === 0) {
      const own = new Set(going.map((stack) => stacks.position[stack]));
      const free = freeSlots(binder, { has: (one) => slots.has(one) && !own.has(one) }, going.length, readSlot(slot));
      if (free.length < going.length) say(`${counted(going.length - free.length, "card")} did not fit behind this slot.`, { bad: true });
      send(free.map((one, index) => ({ stack: going[index]!, to: name, position: one, ...amount })), words);
      return;
    }
    const together = () => send(into(slot), words);
    if (!anchor || there.every((stack) => isSameCopy(stack, first))) return together();
    const from = storageOf(library, first) === name && readSlot(stacks.position[first]) ? stacks.position[first]! : null;
    const swap: MenuEntry = {
      label: "Swap places",
      icon: "refresh",
      ...(from === null && { hint: `${nameOf(there[0]!)} is then without a slot` }),
      onSelect: () => send([...into(slot), ...there.map((stack) => ({ stack, to: name, position: from }))], `Swapped ${nameOf(first)} and ${nameOf(there[0]!)}`),
    };
    setAsked({
      anchor,
      label: "This slot is taken",
      entries: [
        ...(going.length === 1 && amount.copies === undefined ? [swap] : []),
        { label: "Put both into this slot", icon: "copies", onSelect: together },
        ...(picked ? [{ label: "Select this card too", icon: "check" as const, onSelect: () => tick(there.map((stack) => keyOf(collection, stack)), true) }] : []),
      ],
    });
  };
  const drop = (key: string, target: string) => {
    const stack = stackOf.get(key);
    if (stack === undefined) return;
    const what = target.slice(0, target.indexOf(":"));
    const where = target.slice(what.length + 1);
    if (what === "slot") toSlot([stack], where, document.querySelector<HTMLElement>(`[data-slot="${CSS.escape(where)}"]`), {});
    else if (what === "section") {
      const section = sections.find((one) => tabOf(one) === where);
      send([{ stack, to: name, position: section === undefined ? null : sectionPosition(section) }], `Moved ${nameOf(stack)} to ${section ?? "no section"}`);
    }
  };
  /** One copy out of the storage, or into it where the cards without one are shown. */
  const moveOne = (stack: number) =>
    move.place(library, [{ stack, to: elsewhere ? name : null, copies: 1 }], `${elsewhere ? "Put" : "Took"} 1 copy of ${nameOf(stack)} ${elsewhere ? `into ${name}` : "out"}`);
  const rightClick = (target: Element): boolean => {
    // While cards are being chosen it would act at once. "In no storage" begins that way, so there only with a card chosen.
    if (picked && (picked.size > 0 || !elsewhere)) return false;
    const slot = target.closest<HTMLElement>("[data-slot]");
    if (!slot) {
      const stack = stackOf.get(keyAt(target) ?? "");
      if (stack !== undefined) moveOne(stack);
      return stack !== undefined;
    }
    const there = slots.get(slot.dataset.slot!) ?? [];
    const [first] = there;
    if (first === undefined) return false;
    if (there.length === 1) moveOne(first);
    else setAsked({ anchor: slot, label: "Take one copy out", entries: there.map((stack) => ({ label: nameOf(stack), hint: copyWords({ ...traitsOf(library, stack), storage: undefined, position: undefined }), icon: "minus", onSelect: () => moveOne(stack) })) });
    return true;
  };
  const fillFree = () => {
    const free = freeSlots(binder!, slots, without.length);
    if (free.length < without.length) say(`${counted(without.length - free.length, "card")} did not fit. Add pages under More, Edit.`, { bad: true });
    const going = without.toSorted((a, b) => nameOf(a).localeCompare(nameOf(b), "en"));
    send(free.map((slot, index) => ({ stack: going[index]!, to: name, position: slot })), `Gave ${counted(free.length, "card")} a slot`);
  };

  const setLook = (next: "pages" | "list") => {
    pick(undefined);
    put({ look: next === "list" ? "list" : undefined });
  };
  const keyOfRow = (row: number) => keyOf(collection, result.stack[row]!);
  const parts = (row: number): RowParts => {
    const stack = result.stack[row]!;
    const printing = stacks.printing[stack]!;
    const card = printings.card[printing]!;
    const key = keyOf(collection, stack);
    return {
      key,
      name: cards.name[card]!,
      to: cardAddress(cards.id[card]!, printingName(library, printing)),
      picture: rowPicture(library, overview, card, printing, [stack], { asCard: false, ownScans: choices?.scans ?? false }),
      stacks: [stack],
      nearMint,
      showPrices,
      select: picked && { checked: picked.has(key), onChange: (on) => tick([key], on) },
      isHere: named.has(stack),
    };
  };
  const isFiltered = filter.text.trim() !== "" || activeFilters(filter).length > 0;
  const list = result.totals.rows === 0
    ? <NothingHere elsewhere={elsewhere} filtered={isFiltered} name={name} kind={tab === ALL ? kind : "section"} onClear={clear} />
    : asList
      ? <CardLines id={`storage-${name}`} library={library} result={result} parts={parts} keyAt={keyOfRow} goTo={goTo} />
      : <StackWall id={`storage-${name}-${tab}`} library={library} result={result} parts={parts} keyAt={keyOfRow} lifts={!picked && !elsewhere && sections.length > 0} goTo={goTo} />;
  const inSection = (test: (section: string | undefined) => boolean) => copiesIn(library, inside.filter((stack) => test(readSection(stacks.position[stack])))).toLocaleString("en-US");
  const tabs = [
    { value: ALL, label: <>All <small>{inSection(() => true)}</small></>, content: tab === ALL && list },
    ...sections.map((one) => ({ value: tabOf(one), label: <DropLabel place={`section:${tabOf(one)}`}>{one} <small>{inSection((section) => section === one)}</small></DropLabel>, content: tab === tabOf(one) && list })),
    { value: NONE, label: <DropLabel place={`section:${NONE}`}>No section <small>{inSection((section) => section === undefined)}</small></DropLabel>, content: tab === NONE && list },
  ];
  const lifted = (key: string) => {
    const stack = stackOf.get(key);
    if (stack === undefined) return null;
    const printing = stacks.printing[stack]!;
    const { address } = rowPicture(library, overview, printings.card[printing]!, printing, [stack], { asCard: false, ownScans: false });
    return <span className={address ? "art" : "art art--none"}>{address ? <img src={address} alt="" /> : nameOf(stack)}</span>;
  };
  return (
    <Page
      isOld={isOld}
      title={name}
      intro={storage?.description || undefined}
      actions={
        <div className="storage-top">
          <Figures totals={contentsOf(library).get(name) ?? NO_CONTENTS} showValue={showPrices} />
          {binder && !elsewhere && !phone && (
            <Segmented
              label="Look"
              value={asPages ? "pages" : "list"}
              onChange={setLook}
              options={[{ value: "pages", label: <><Icon name="tiles" />Pages</> }, { value: "list", label: <><Icon name="list" />List</> }]}
            />
          )}
          <ButtonLink to={`/add?${new URLSearchParams({ storage: name })}`}><Icon name="plus" /><span>Add<span className="storage-add-what"> cards</span></span></ButtonLink>
        </div>
      }
    >
      <Places lifted={lifted} onDrop={drop} onRest={(target) => target.startsWith("page:") && put({ page: target.slice(5), at: undefined, card: undefined })}>
        <div className="storage-bar">
          <SearchInput label={`Search this ${kind}`} value={typed} onChange={search} />
          {binder && !elsewhere && phone && <IconButton icon={asPages ? "list" : "tiles"} label={asPages ? "Show as a list" : "Show the pages"} onClick={() => setLook(asPages ? "list" : "pages")} />}
          <Chips label="Filters">
            <MenuChip
              label="Cards"
              on={elsewhere}
              entries={[
                { label: `In this ${kind}`, checked: !elsewhere, onSelect: () => { pick(undefined); put({ from: undefined }); } },
                { label: "In no storage", hint: "To put them in here", checked: elsewhere, onSelect: () => { pick(new Set()); put({ from: NONE }); } },
              ]}
            >
              {elsewhere ? "In no storage" : `In this ${kind}`}
            </MenuChip>
            {filters.chips}
          </Chips>
          {!picked && inside.length > 0 && <span className="storage-move"><Button onClick={() => pick(new Set())}><Icon name="forward" />Move</Button></span>}
          {!asPages && (
            <MenuButton
              label={`Sort: ${STORAGE_SORTS[sortKey]}`}
              entries={[
                ...STORAGE_SORT_KEYS.filter((key) => key !== "relevance").map((key) => ({ label: STORAGE_SORTS[key], checked: key === sortKey, onSelect: () => setSort(startSort(key)) })),
                "line",
                { label: "Reversed", checked: descending !== startSort(sortKey).descending, onSelect: () => setSort({ ...sort, descending: !descending }) },
              ]}
            >
              <Icon name="sort" /><span className="storage-sort">{STORAGE_SORTS[sortKey]}</span>
            </MenuButton>
          )}
          {asPages && (
            <MenuButton
              label="What is shown"
              icon="eye"
              entries={[
                { label: "Signs on the cards", hint: "Language, edition, condition, code", icon: "tag", checked: hasSigns, onSelect: () => setSigns(!hasSigns) },
                { label: "Mark Near Mint too", icon: "check", checked: nearMint, disabled: !hasSigns, onSelect: () => remember({ cards: { near_mint: !nearMint } }) },
              ]}
            />
          )}
          {!asPages && (
            <MenuButton
              label="What is shown"
              icon="eye"
              entries={[
                { label: "Pictures", icon: "tiles", checked: !asList && !isSmall, onSelect: () => { remember({ cards: { look: "tiles" } }); setSmall(false); } },
                ...(!phone ? [{ label: "Small pictures", icon: "sets" as const, checked: !asList && isSmall, onSelect: () => { remember({ cards: { look: "tiles" } }); setSmall(true); } }] : []),
                { label: "List", icon: "list", checked: asList, onSelect: () => remember({ cards: { look: "list" } }) },
                "line",
                { label: "My scans", hint: "Instead of catalog pictures", icon: "camera", checked: choices?.scans ?? false, onSelect: () => remember({ cards: { scans: !choices?.scans } }) },
                { label: "Prices and value", icon: "value", checked: showPrices, onSelect: () => remember({ cards: { prices: !showPrices } }) },
                { label: "Mark Near Mint too", icon: "check", checked: nearMint, onSelect: () => remember({ cards: { near_mint: !nearMint } }) },
              ]}
            />
          )}
          <MenuButton
            label="More"
            entries={[
              undo,
              { label: storage ? "Edit" : "Describe this storage", hint: "Name, photo, pages, sections", icon: "edit", onSelect: () => setWindow("edit") },
              { label: "Show in the collection", icon: "cards", to: `/cards?${new URLSearchParams({ owned: "owned", storages: name })}` },
              ...(storage ? ["line" as const, { label: "Delete", icon: "trash" as const, danger: true, onSelect: () => (inside.length === 0 ? remove.run({ file, name, to: null }) : setWindow("delete")) }] : []),
            ]}
          />
        </div>
        <RightClick run={rightClick} className="storage-cards"><CardSummaries library={library} prices={showPrices}>
          {asPages ? (
            <BinderPages
              library={library}
              overview={overview}
              signs={hasSigns ? { nearMint } : undefined}
              binder={binder}
              slots={slots}
              without={without}
              at={at}
              isHere={(stack) => named.has(stack)}
              page={params.get("page")}
              onPage={(page) => put({ page: `${page}`, at: undefined, card: undefined })}
              matching={isFiltered ? new Set(result.stack) : undefined}
              byPlace={place !== undefined}
              picked={picked}
              onPick={tick}
              onPlace={(slot, anchor) => toSlot(chosen, slot, anchor, some)}
              onFill={fillFree}
            />
          ) : sections.length > 0 && !elsewhere ? (
            <Tabs label="Sections" value={tab} onChange={(next) => { pick(picked && new Set()); put({ section: next === ALL ? undefined : next, at: undefined, card: undefined }); }} tabs={tabs} />
          ) : list}
        </CardSummaries></RightClick>
      </Places>
      <NotSavedNote change={move} />
      <PartsSaved progress={move.progress} />
      {window_ !== "delete" && <NotSavedNote change={remove} />}
      {picked && (
        <SelectionBar
          count={copies ?? copiesIn(library, chosen)}
          unit="copy"
          onClear={() => pick(new Set())}
          hint={asPages ? "Tap a card, then its new place" : "Tap cards to select them"}
          start={
            <>
              {!asPages && result.totals.rows > 0 && <Button small look="quiet" onClick={() => pick(new Set([...result.stack].map((stack) => keyOf(collection, stack))))}>Select all</Button>}
              <Button small look="quiet" onClick={() => { pick(undefined); put({ from: undefined }); }}>Done</Button>
            </>
          }
        >
          {single !== undefined && <span className="storage-chosen">{nameOf(single)}</span>}
          {most > 1 && <Stepper label={`How many copies of ${nameOf(single!)}`} value={copies ?? most} min={1} max={most} onChange={setPart} />}
          {elsewhere
            ? <Button small data-saves look="main" onClick={() => toTarget({ to: name })}>Put in here</Button>
            : (
              <>
                <Button small data-saves look="main" onClick={() => setWindow("move")}>{asPages ? "Other storage" : "Move"}</Button>
                <Button small data-saves onClick={() => toTarget({ to: null })}>Take out</Button>
              </>
            )}
        </SelectionBar>
      )}
      {filters.dialogs}
      <MenuAt anchor={asked?.anchor ?? null} label={asked?.label ?? ""} entries={asked?.entries ?? []} onClose={() => setAsked(undefined)} />
      {failed && window_ && <Note kind="bad" action={<Button small onClick={reloadPage}>Reload the page</Button>}>This window could not be loaded.</Note>}
      {more && (
        <>
          <more.MoveDialog
            open={window_ === "move"}
            library={library}
            stacks={chosen}
            copies={copies}
            sections={sections.length > 0 ? { storage: name, names: sections } : undefined}
            onClose={() => setWindow(undefined)}
            onMove={(target) => {
              toTarget(target);
              setWindow(undefined);
            }}
          />
          <more.StorageDialog
            open={window_ === "edit"}
            file={file}
            storage={storage}
            start={name}
            names={storages.data.map((one) => one.name)}
            sections={sections}
            onClose={() => setWindow(undefined)}
            onSaved={(next) => next !== name && void navigate(storageAddress(next), { replace: true, state: { renamedFrom: name } })}
          />
          <more.DeleteStorageDialog open={window_ === "delete"} file={file} name={name} copies={copiesIn(library, inside)} others={storages.data.filter((one) => one.name !== name).map((one) => one.name)} change={remove} onClose={() => setWindow(undefined)} />
        </>
      )}
    </Page>
  );
}

/** The key of the stack that a picture or a line shows. */
const keyAt = (target: Element): string | undefined =>
  (target.closest<HTMLElement>("[data-stack]") ?? target.closest(".lines-list li")?.querySelector<HTMLElement>("[data-stack]"))?.dataset.stack;

function DropLabel({ place, children }: { place: string; children: ReactNode }) {
  return <span className="storage-tab" {...useDrop(place)}>{children}</span>;
}

function NotThere({ name }: { name: string }) {
  return (
    <Page title={name}>
      <Empty icon="storage" title="This storage is not in the open collection" action={<ButtonLink look="main" to="/storage">All storages</ButtonLink>}>It was renamed or deleted, or it belongs to another collection.</Empty>
    </Page>
  );
}

function NothingHere({ elsewhere, filtered, name, kind, onClear }: { elsewhere: boolean; filtered: boolean; name: string; kind: string; onClear: () => void }) {
  if (filtered) return <Empty icon="search" title="No card matches" action={<Button onClick={onClear}>Clear search and filters</Button>} />;
  if (elsewhere) return <Empty icon="check" title="Every card has a storage" />;
  return <Empty icon="storage" title={`No cards in this ${kind} yet`} action={<ButtonLink look="main" to={`/add?${new URLSearchParams({ storage: name })}`}>Add cards</ButtonLink>} />;
}

/** The same rows in the order of the slots or sections. */
function byPosition(library: Library, result: Result, descending: boolean): Result {
  const { position } = library.stacks;
  const direction = descending ? -1 : 1;
  const order = Array.from(result.stack, (_, row) => row).toSorted((a, b) => direction * comparePositions(position[result.stack[a]!]!, position[result.stack[b]!]!) || a - b);
  const sorted = (column: Int32Array) => Int32Array.from(order, (row) => column[row]!);
  return { ...result, card: sorted(result.card), printing: sorted(result.printing), stack: sorted(result.stack), copies: Float64Array.from(order, (row) => result.copies[row]!), from: Uint8Array.from(order, (row) => result.from[row]!) };
}
