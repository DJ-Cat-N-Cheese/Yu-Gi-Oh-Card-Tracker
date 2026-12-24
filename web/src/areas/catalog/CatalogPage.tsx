import "./catalog.css";

import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";

import { messageOf } from "../../api/errors";
import { cardPicture, printingId } from "../../data/addresses";
import { countOf, QUESTIONS, repairQuery } from "../../data/cardQuestions";
import { useLibrary } from "../../data/catalog";
import { useChoice } from "../../data/choice";
import { type Library, printingName } from "../../data/library";
import { longDate } from "../../data/money";
import { evaluate, rowPrice, type Sort, SORT_LABELS, sortBy, type SortKey } from "../../data/query/evaluate";
import type { Filter } from "../../data/query/filter";
import { dayOfSet, newestSets, setProgress } from "../../data/query/sets";
import { fold } from "../../data/text";
import { useAddressFilter } from "../../data/useAddressFilter";
import { useUndoEntry } from "../../data/lastUndo";
import { migrationQuery } from "../../data/ownChanges";
import { Button, ButtonLink } from "../../ui/Button";
import { CardTile } from "../../ui/CardTile";
import { SearchInput } from "../../ui/Field";
import { counted } from "../../ui/Figures";
import type { ListFilter } from "../../ui/filters/FilterDialog";
import { useFilters } from "../../ui/filters/useFilters";
import { Icon } from "../../ui/Icon";
import { Link } from "../../ui/Link";
import { LoadingRows } from "../../ui/Loading";
import { MenuButton } from "../../ui/Menu";
import { useArrived } from "../../ui/useArrived";
import { OwnChangesNote } from "../../ui/OwnChangesNote";
import { Empty, Page } from "../../ui/Page";
import { Price } from "../../ui/Price";
import { RarityStamp } from "../../ui/Rarity";
import { Row, Thumb } from "../../ui/Row";
import { Segmented } from "../../ui/Segmented";
import { useMedia } from "../../ui/useMedia";
import { VirtualList, VirtualWall } from "../../ui/Virtual";
import { AddByLink } from "./AddByLink";
import { CardEditor } from "./CardEditor";
import { Changed } from "./Changed";
import { ownQuery, setTimes } from "./data";
import { SetEditor } from "./SetEditor";

const VIEWS = { printings: "Printings", cards: "Cards", sets: "Sets", changed: "Changed" } as const;
type View = keyof typeof VIEWS;
/** Nothing here is about what somebody owns. */
const NO_COLLECTION: readonly string[] = [];
const FIXED: Partial<Filter> = { owned: "all" };
const NO_CHIPS: ListFilter[] = [];
const ORDERS: Record<"printings" | "cards", SortKey[]> = {
  printings: ["name", "newest", "set_code", "rarity", "price", "attack", "defense", "level", "printings"],
  cards: ["name", "newest", "price", "attack", "defense", "level", "printings"],
};
const SET_ORDERS = { newest: "Newest", name: "Name", changed: "Last changed" } as const;
/** As they stand in the address: `name`, `-name`. */
const orders = (view: keyof typeof ORDERS) => ORDERS[view].flatMap((key) => [key, `-${key}`]);
const SIDE_BY_SIDE = "(min-width: 1000px)";

/** The card database: look up and correct cards, printings and whole sets. */
export function Component() {
  const { library, error, retry } = useLibrary(NO_COLLECTION);
  const own = useQuery(ownQuery);
  const repairs = useQuery(repairQuery);
  const arrived = useArrived(useQuery(migrationQuery).isPending, repairs.isPending); // what they say stands above everything
  const unclear = countOf(repairs.data?.groups ?? [], true);
  const address = useAddressFilter(FIXED);
  const { params, typed, search } = address;
  const undo = useUndoEntry();
  const isWide = useMedia(SIDE_BY_SIDE);
  const asked = params.get("view") ?? "";
  const view: View = Object.hasOwn(VIEWS, asked) ? (asked as View) : "printings";
  const card = Number(params.get("card")) || undefined;
  const set = params.get("set") ?? undefined;
  const isOpen = view === "sets" ? set !== undefined : card !== undefined || (view === "changed" && set !== undefined);

  /** The address of the same list with something else opened beside it. */
  const to = (open: { card?: number; printing?: string; set?: string; view?: View }): string => {
    const next = new URLSearchParams(params);
    next.delete("add");
    for (const key of ["card", "printing", "set"] as const) {
      if (open[key] === undefined) next.delete(key);
      else next.set(key, String(open[key]));
    }
    if (open.view) next.set("view", open.view);
    return `/catalog?${next}`;
  };

  if (error) {
    return (
      <Page title="Card catalog">
        <Empty icon="warning" title="The cards could not be loaded" action={<Button look="main" onClick={retry}>Try again</Button>}>Nothing is lost. {messageOf(error)}</Empty>
      </Page>
    );
  }
  const actions = (
    <>
      <Button onClick={() => address.put({ add: "link" })}><Icon name="plus" />Add by link</Button>
      <MenuButton label="More" entries={[undo]} />
    </>
  );
  if (!library || !arrived) return <Page title="Card catalog" actions={actions}><LoadingRows label="Loading the cards" /></Page>;
  const list = (
    <div className="catalog-list">
      {view === "changed" ? <Changed own={own.data} error={own.error} library={library} to={to} selected={card} />
        : view === "sets" ? <Sets library={library} typed={typed} search={search} to={to} selected={set} />
        : <Cards key={view} view={view} library={library} address={address} to={to} selected={card} />}
    </div>
  );
  const editor = isOpen && (
    <section className="catalog-editor" aria-label="Edit">
      {!isWide && <ButtonLink look="quiet" small to={to({})}><Icon name="back" />Back to the list</ButtonLink>}
      {set !== undefined && card === undefined
        ? <SetEditor key={set} library={library} id={set} to={to} />
        : <CardEditor key={card} library={library} id={card!} printing={params.get("printing") ?? undefined} to={to} />}
    </section>
  );
  return (
    <Page title="Card catalog" actions={actions}>
      <OwnChangesNote />
      {unclear > 0 && <p className="small"><Link to={QUESTIONS}>Code and language do not match: {counted(unclear, "card")}</Link></p>}
      <Segmented
        label="Show"
        value={view}
        onChange={(next) => {
          address.put({ view: next === "printings" ? undefined : next, sort: undefined, card: undefined, printing: undefined, set: undefined });
        }}
        options={(Object.keys(VIEWS) as View[]).map((value) => ({ value, label: VIEWS[value] }))}
      />
      <div className="catalog">
        {(isWide || !isOpen) && list}
        {editor || (isWide && <div className="catalog-nothing"><Empty icon="edit" title="Choose something to change" /></div>)}
      </div>
      <AddByLink from={params.get("add") ?? undefined} onClose={() => address.put({ add: undefined })} />
    </Page>
  );
}

type To = (open: { card?: number; printing?: string; set?: string; view?: View }) => string;

function Cards({ view, library, address, to, selected }: { view: "printings" | "cards"; library: Library; address: ReturnType<typeof useAddressFilter>; to: To; selected: number | undefined }) {
  const { params, put, typed, search, filter, setFilter, clear, serverHits } = address;
  const own = useQuery(ownQuery).data;
  const changed = useMemo(() => new Set(own?.cards.map(({ card_id }) => card_id)), [own]);
  const [look, setLook] = useChoice("catalog.look", "list", ["list", "tiles"]);
  const [order, setOrder] = useChoice(`catalog.order_${view}`, "name", orders(view));
  const isTiles = (params.get("as") ?? look) === "tiles";
  const text = params.get("sort") ?? order;
  const key = text.replace(/^-/, "") as SortKey;
  const { key: sortKey, descending }: Sort = ORDERS[view].includes(key) ? { key, descending: text.startsWith("-") } : sortBy("name");
  const setSort = (next: Sort) => {
    const sort = `${next.descending ? "-" : ""}${next.key}`;
    setOrder(sort);
    put({ sort });
  };
  const result = useMemo(() => evaluate(library, { filter, sort: { key: sortKey, descending }, view, serverHits }), [library, filter, sortKey, descending, view, serverHits]);
  const { rows } = result.totals;
  const unit = view === "cards" ? "card" : "printing";
  const filters = useFilters({ library, filter, onChange: setFilter, own: NO_CHIPS, rows: counted(rows, unit) });
  const parts = (row: number) => {
    const card = result.card[row]!;
    const printing = result.printing[row]!;
    const id = library.cards.id[card]!;
    const isPrinting = view === "printings" && printing >= 0;
    const image = isPrinting ? library.printings.image[printing] : undefined;
    const main = library.cards.images[card]![0]!;
    const name = isPrinting ? printingId({ ...printingName(library, printing), image: image === main ? null : image! }) : undefined;
    return {
      key: `${id}/${name ?? ""}`,
      id,
      name: library.cards.name[card]!,
      code: isPrinting ? library.printings.code[printing]! : undefined,
      rarity: isPrinting ? library.rarities[library.printings.rarity[printing]!]! : undefined,
      set: isPrinting ? library.sets[library.printings.set[printing]!]!.name : undefined,
      picture: cardPicture(image ?? main),
      to: to(name === undefined ? { card: id } : { card: id, printing: name }),
      isOpen: id === selected && (name === undefined || name === params.get("printing")),
      price: rowPrice(library, result, row),
    };
  };
  return (
    <>
      <div className="catalog-bar">
        <SearchInput label={`Search ${view}`} value={typed} onChange={search} />
        <div className="catalog-chips">
          {filters.chips}
          <MenuButton
            label={`Sort: ${SORT_LABELS[sortKey]}`}
            entries={[
              ...ORDERS[view].map((one) => ({ label: SORT_LABELS[one], checked: one === sortKey, onSelect: () => setSort(sortBy(one)) })),
              "line",
              { label: "Reversed", checked: descending !== sortBy(sortKey).descending, onSelect: () => setSort({ key: sortKey, descending: !descending }) },
            ]}
          >
            <Icon name="sort" />{SORT_LABELS[sortKey]}
          </MenuButton>
          <Segmented
            label="View"
            value={isTiles ? "tiles" : "list"}
            onChange={(next) => {
              setLook(next);
              put({ as: next });
            }}
            options={[{ value: "list", label: <><Icon name="list" /><span className="sr">List</span></> }, { value: "tiles", label: <><Icon name="tiles" /><span className="sr">Pictures</span></> }]}
          />
        </div>
        <span className="small" role="status">{counted(rows, unit)}</span>
      </div>
      {rows === 0 ? <Empty icon="search" title={`No ${unit} matches`} action={<Button look="main" onClick={clear}>Show all</Button>} />
        : isTiles ? (
          <VirtualWall
            id={`catalog-${view}`}
            label={VIEWS[view]}
            count={rows}
            render={(row) => {
              const { key: id, name, to: link, picture, code, rarity, price } = parts(row);
              return <CardTile key={id} name={name} to={link} picture={picture} code={code} rarity={rarity} price={price} first={row < 9} />;
            }}
          />
        ) : (
          <VirtualList
            id={`catalog-${view}-list`}
            label={VIEWS[view]}
            count={rows}
            rowHeight={78}
            render={(row) => {
              const { key: id, id: card, name, to: link, picture, code, rarity, set, price, isOpen } = parts(row);
              return (
                <Row
                  key={id}
                  title={isOpen ? <span className="catalog-open">{name}<span className="sr"> (open)</span></span> : name}
                  to={link}
                  before={<Thumb picture={picture} />}
                  detail={code ? <><span className="catalog-code">{code} {rarity && <RarityStamp rarity={rarity} />}</span>{set}</> : `${card}`}
                  figure={<span className="catalog-end"><Price price={price} />{view === "cards" && changed.has(card) && <small>changed</small>}</span>}
                />
              );
            }}
          />
        )}
      {filters.dialogs}
    </>
  );
}

function Sets({ library, typed, search, to, selected }: { library: Library; typed: string; search: (text: string) => void; to: To; selected: string | undefined }) {
  const [order, setOrder] = useChoice("catalog.order_sets", "newest", Object.keys(SET_ORDERS) as (keyof typeof SET_ORDERS)[]);
  const own = useQuery(ownQuery).data;
  const progress = useMemo(() => setProgress(library), [library]);
  const all = useMemo(() => {
    const newest = newestSets(library);
    if (order === "name") return newest.toSorted((a, b) => library.sets[a]!.name.localeCompare(library.sets[b]!.name, "en", { numeric: true }));
    if (order === "newest") return newest;
    const time = setTimes(own?.sets ?? []);
    return newest.toSorted((a, b) => time(library.sets[b]!).localeCompare(time(library.sets[a]!)));
  }, [library, order, own]);
  const words = fold(typed).split(" ").filter(Boolean);
  const shown = all.filter((set) => {
    const text = fold(`${library.sets[set]!.name} ${library.sets[set]!.code}`);
    return words.every((word) => text.includes(word));
  });
  return (
    <>
      <div className="catalog-bar">
        <SearchInput label="Search sets" value={typed} onChange={search} />
        <div className="catalog-chips">
          <MenuButton label={`Sort: ${SET_ORDERS[order]}`} entries={(Object.keys(SET_ORDERS) as (keyof typeof SET_ORDERS)[]).map((one) => ({ label: SET_ORDERS[one], checked: one === order, onSelect: () => setOrder(one) }))}>
            <Icon name="sort" />{SET_ORDERS[order]}
          </MenuButton>
        </div>
        <span className="small" role="status">{`${shown.length.toLocaleString("en-US")} ${shown.length === 1 ? "set" : "sets"}`}</span>
      </div>
      {shown.length === 0 ? <Empty icon="search" title="No set matches" action={<Button look="main" onClick={() => search("")}>Show all</Button>} /> : (
        <VirtualList
          id="catalog-sets"
          label="Sets"
          count={shown.length}
          rowHeight={64}
          render={(row) => {
            const set = library.sets[shown[row]!]!;
            const day = dayOfSet(set);
            return (
              <Row
                key={set.id}
                title={set.id === selected ? <span className="catalog-open">{set.name}<span className="sr"> (open)</span></span> : set.name}
                to={to({ set: set.id })}
                before={<Thumb picture={set.picture ?? undefined} icon="sets" />}
                detail={[set.code, counted(progress[shown[row]!]!.cards, "card"), day && longDate(day)].filter(Boolean).join(" · ")}
              />
            );
          }}
        />
      )}
    </>
  );
}
