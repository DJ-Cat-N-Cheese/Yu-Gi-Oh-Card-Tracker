import "./sets.css";

import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { useNavigate, useParams } from "react-router";

import { messageOf } from "../../api/errors";
import { cardAddress, setAddress, setPicture } from "../../data/addresses";
import { sharedCode, stacksOfCard, stacksOfPrinting, summarise } from "../../data/copies";
import { type CardSet, idOfPrinting, type Library, printingName } from "../../data/library";
import { longDate, today } from "../../data/money";
import { type OpenLibrary, useOwnedLibrary } from "../../data/openLibrary";
import { usePreferences } from "../../data/preferences";
import { productsOfSetQuery } from "../../data/products";
import { evaluate, rowPrice, type Sort, SORT_LABELS, sortBy, type SortKey } from "../../data/query/evaluate";
import type { Filter } from "../../data/query/filter";
import { dayOfSet, setProgress } from "../../data/query/sets";
import { overviewQuery, rowPicture } from "../../data/rowPicture";
import { useAddressFilter } from "../../data/useAddressFilter";
import { Button, ButtonLink } from "../../ui/Button";
import { CardTile } from "../../ui/CardTile";
import { Chip, Chips } from "../../ui/Chip";
import { SearchInput } from "../../ui/Field";
import { counted } from "../../ui/Figures";
import type { ListFilter } from "../../ui/filters/FilterDialog";
import { useFilters } from "../../ui/filters/useFilters";
import { useFailedPictures } from "../../ui/failedPicture";
import { Icon } from "../../ui/Icon";
import { Bone, LoadingWall } from "../../ui/Loading";
import { MenuButton } from "../../ui/Menu";
import { Note } from "../../ui/Note";
import { Empty, Page } from "../../ui/Page";
import { Segmented } from "../../ui/Segmented";
import { VirtualWall } from "../../ui/Virtual";
import { loadLater } from "../../ui/loadLater";
import { reloadPage } from "../../ui/reloadPage";
import type { SetTask } from "../../ui/SetWindows";
import { CardSummaries } from "../../ui/summary/CardSummaries";
import { useArrived } from "../../ui/useArrived";
import { Cover } from "./Cover";
import { isSoon, rarestOf } from "./list";
import { Owned } from "./Owned";
import { Sealed } from "./Sealed";

const windows = loadLater(() => import("./windows"));
const CHIPS: ListFilter[] = ["rarities"];
const ORDERS: SortKey[] = ["set_code", "name", "rarity", "price", "copies"];
const OWNED = ["all", "owned", "missing"] as const;

/** The cover is on its way before the page is. */
export function ahead({ code }: { code?: string | undefined }): void {
  if (code && !code.includes(" ")) new Image().src = setPicture(code);
}

/** One set: what is there, and what is missing in grey. */
export function Component() {
  const { code = "" } = useParams();
  const state = useOwnedLibrary();
  const { library, error, retry } = state;
  if (error) {
    return (
      <Page title="Set">
        <Empty icon="warning" title="The set could not be loaded" action={<Button look="main" onClick={retry}>Try again</Button>}>Nothing is lost. {messageOf(error)}</Empty>
      </Page>
    );
  }
  if (!library) return <Page title="Set"><Bone className="sets-bone" /><LoadingWall code label="Loading the set" /></Page>;
  const wanted = library.sets.findIndex((one) => one.id === code);
  const position = wanted >= 0 ? wanted : library.sets.findIndex((one) => one.code.toLowerCase() === code.toLowerCase());
  const set = library.sets[position];
  if (!set) {
    return (
      <Page title="Set not found">
        <Empty icon="search" title="This set is not in the catalog" action={<ButtonLink look="main" to="/sets">To all sets</ButtonLink>} />
      </Page>
    );
  }
  return <SetView key={set.id} state={state} library={library} set={set} position={position} />;
}

function SetView({ state: { open, isOld, pricesError, retry }, library, set, position }: { state: OpenLibrary; library: Library; set: CardSet; position: number }) {
  const choices = usePreferences()?.cards;
  const navigate = useNavigate();
  const overview = useQuery(overviewQuery).data;
  const [lost, lose] = useFailedPictures();
  const [task, setTask] = useState<SetTask>();
  const arrived = useArrived(useQuery(productsOfSetQuery(set)).isLoading); // they stand above the cards
  const { module: more, failed } = windows.useWindows(task !== undefined);
  const counts = open.from === "all" || (open.from === "open" && open.file !== null);
  const fixed = useMemo<Partial<Filter>>(() => ({ sets: [set.id], owned: "all" }), [set.id]);
  const { params, put, typed, search, filter: withSet, setFilter, serverHits } = useAddressFilter(fixed);
  const asked = params.get("show");
  const owned = counts && (asked === "owned" || asked === "missing") ? asked : "all";
  const byCard = params.get("by") === "card";
  const view = byCard ? "cards" : "printings";
  const text = params.get("sort") ?? "";
  const key = text.replace(/^-/, "") as SortKey;
  const sort: Sort = ORDERS.includes(key) ? { key, descending: text.startsWith("-") } : sortBy("set_code");
  const setSort = (next: Sort) => put({ sort: `${next.descending ? "-" : ""}${next.key}` });
  const { key: sortKey, descending } = sort;
  const all = useMemo(() => evaluate(library, { filter: withSet, sort: { key: sortKey, descending }, view, serverHits }), [library, withSet, sortKey, descending, view, serverHits]);
  const result = useMemo(
    () => (owned === "all" ? all : evaluate(library, { filter: { ...withSet, owned }, sort: { key: sortKey, descending }, view, serverHits })),
    [all, library, withSet, owned, sortKey, descending, view, serverHits],
  );
  const progress = useMemo(() => setProgress(library)[position]!, [library, position]);
  // Which set it is stands above. The other filters can be changed.
  const filter = { ...withSet, sets: [] };
  const { rows } = result.totals;
  const unit = byCard ? "card" : "printing";
  const filters = useFilters({ library, filter, onChange: setFilter, own: CHIPS, rows: counted(rows, unit) });
  const day = dayOfSet(set);
  const has = all.copies.reduce((sum, copies) => sum + (copies > 0 ? 1 : 0), 0);
  const numberOf = { all: all.totals.rows, owned: has, missing: all.totals.rows - has };
  const part = byCard ? { owned: progress.ownedCards, total: progress.cards } : { owned: progress.owned, total: progress.printings };
  const showPrices = choices?.prices ?? true;
  return (
    <Page
      title={set.name}
      isOld={isOld}
      band={{
        className: "sets-hero",
        before: <>
          {set.picture && !lost.has(set.picture) && <img key={set.picture} className="sets-blur" src={set.picture} alt="" onError={() => lose(set.picture!)} />}
          <Cover set={set} rarest={rarestOf(library)} first />
        </>,
        below: (
          <>
            <p className="sets-line">
              <span>{set.code}</span>
              <span data-tip="Cards in the set"><Icon name="cards" /><span aria-hidden="true">{progress.cards.toLocaleString("en-US")}</span><span className="sr">{counted(progress.cards, "card")}</span></span>
              <span data-tip="Printings in the set"><Icon name="printings" /><span aria-hidden="true">{progress.printings.toLocaleString("en-US")}</span><span className="sr">{counted(progress.printings, "printing")}</span></span>
              <span>{day ? `${isSoon(day, today()) ? "Comes out " : ""}${longDate(day)}` : "Day not known"}</span>
            </p>
            {counts && part.total > 0 && <Owned {...part} unit={`${unit}s`} exact />}
            {counts && byCard && progress.elsewhere > 0 && <small>{progress.elsewhere.toLocaleString("en-US")} more owned from other sets</small>}
            {set.code !== "" && (
              <div className="sets-actions">
                {progress.cards > 0 && <ButtonLink to={`/add?${new URLSearchParams({ sets: set.id })}`}><Icon name="plus" />Add cards</ButtonLink>}
                <MenuButton label="More for this set" entries={[
                  { label: "Check this set for updates", icon: "refresh", onSelect: () => setTask("check") },
                  { label: "Change set picture", icon: "sets", onSelect: () => setTask("picture") },
                  { label: "Correct set data", icon: "edit", onSelect: () => setTask("data") },
                  { label: "Add a printing", icon: "plus", to: `/catalog?${new URLSearchParams({ view: "sets", set: set.id })}` },
                ]} />
              </div>
            )}
          </>
        ),
      }}
    >
      {pricesError && <Note kind="warn" action={<Button small onClick={retry}>Try again</Button>}>The prices could not be loaded. {messageOf(pricesError)}</Note>}
      {!arrived && <LoadingWall code label="Loading the set" />}
      {arrived && <Sealed set={set} showPrices={showPrices} />}
      {arrived && (
        <div className="sets-bar">
          <Segmented label="Show" value={view} onChange={(next) => put({ by: next === "cards" ? "card" : undefined })} options={[{ value: "cards", label: "By card" }, { value: "printings", label: "By printing" }]} />
          <SearchInput label="Search this set" value={typed} onChange={search} />
          <Chips label="Filters">
            {counts && OWNED.map((one) => (
              <Chip key={one} on={one === owned} onChange={() => put({ show: one === "all" || one === owned ? undefined : one })}>{`${{ all: "All", owned: "Owned", missing: "Missing" }[one]} ${numberOf[one].toLocaleString("en-US")}`}</Chip>
            ))}
            {filters.chips}
          </Chips>
          <MenuButton
            label={`Sort: ${SORT_LABELS[sortKey]}`}
            entries={[
              ...ORDERS.filter((one) => counts || one !== "copies").map((one) => ({ label: SORT_LABELS[one], checked: one === sortKey, onSelect: () => setSort(sortBy(one)) })),
              "line",
              { label: "Reversed", checked: descending !== sortBy(sortKey).descending, onSelect: () => setSort({ key: sortKey, descending: !descending }) },
            ]}
          >
            <Icon name="sort" /><span className="sets-sort">{SORT_LABELS[sortKey]}</span>
          </MenuButton>
        </div>
      )}
      {arrived && rows > 0 && (
        <CardSummaries library={library}>
          <VirtualWall
            id={`set-${set.id}-${view}`}
            label={byCard ? "Cards" : "Printings"}
            count={rows}
            render={(row) => {
              const [card, printing] = [result.card[row]!, result.printing[row]!];
              const name = library.cards.name[card]!;
              const stacks = byCard ? stacksOfCard(library, card).filter((stack) => library.printings.set[library.stacks.printing[stack]!] === position) : [...stacksOfPrinting(library, printing)];
              const address = cardAddress(library.cards.id[card]!, printing < 0 ? undefined : printingName(library, printing), byCard ? "card" : "printing");
              const listed = printing < 0 ? undefined : library.printings.code[printing];
              return (
                <CardTile
                  key={byCard ? library.cards.id[card]! : idOfPrinting(library, printing) + library.cards.id[card]!}
                  name={name}
                  to={address}
                  picture={rowPicture(library, overview, card, printing, stacks, { asCard: byCard, ownScans: false }).address}
                  count={counts ? result.copies[row]! : undefined}
                  price={rowPrice(library, result, row)}
                  showPrice={showPrices}
                  copies={summarise(library, stacks, choices?.near_mint ?? false)}
                  first={row < 14}
                  {...(counts && result.copies[row] === 0 && { add: { label: `Add ${name}${byCard || !listed ? "" : `, ${listed}`}`, to: `${address}${address.includes("?") ? "&" : "?"}add=1` } })}
                  {...(!byCard && { code: sharedCode(library, stacks) ?? listed, rarity: library.rarities[library.printings.rarity[printing]!]! })}
                />
              );
            }}
          />
        </CardSummaries>
      )}
      {arrived && rows === 0 && (progress.cards === 0
        ? <Empty icon="cards" title="No card of this set is known yet" />
        : (
          <Empty
            icon={owned === "missing" && has > 0 && has === numberOf.all ? "check" : "search"}
            title={owned === "missing" && has > 0 && has === numberOf.all ? "Nothing is missing" : owned === "owned" && numberOf.all > 0 ? "You own none of these" : "No card matches"}
            action={<Button look="main" onClick={() => { search(""); void navigate(setAddress(set.id), { replace: true }); }}>Show the whole set</Button>}
          />
        ))}
      {filters.dialogs}
      {failed && task && <Note kind="bad" action={<Button small onClick={reloadPage}>Reload the page</Button>}>This window could not be loaded.</Note>}
      {more && <more.SetWindow task={task} set={set} onClose={() => setTask(undefined)} onRenamed={({ code, name }) => set.id !== set.code && void navigate(setAddress(`${code}:${name}`), { replace: true })} />}
    </Page>
  );
}
