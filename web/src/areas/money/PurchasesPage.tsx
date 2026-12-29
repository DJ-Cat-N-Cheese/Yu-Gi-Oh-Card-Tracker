import "./money.css";

import { useInfiniteQuery, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useId, useState } from "react";
import { useNavigate } from "react-router";

import { productsQuery } from "../../data/products";
import { Button, ButtonLink } from "../../ui/Button";
import { KeptList } from "../../ui/keptPlaces";
import { Chip, Chips, FilterChip, MenuChip } from "../../ui/Chip";
import { Dialog } from "../../ui/Dialog";
import { DateField, SearchInput } from "../../ui/Field";
import { Icon } from "../../ui/Icon";
import { LoadingRows } from "../../ui/Loading";
import { Note } from "../../ui/Note";
import { Empty, Page } from "../../ui/Page";
import { useAddress } from "../../ui/useAddress";
import { useAddressText } from "../../ui/useAddressText";
import { useArrived } from "../../ui/useArrived";
import { fieldsReady } from "../../ui/useField";
import { useDay } from "../../ui/useReadField";
import { Banners, useBannersComing } from "./Banners";
import { entriesQuery, type Entry, type Filter, isTold, reasonOf, type Schemas, sellersQuery, type Show, SHOWS } from "./data";
import { EntryForm } from "./EntryForm";
import { EntryItem } from "./EntryItem";
import { OldOrdersNote } from "./OldOrders";
import { amount, isZero, number, type Period, periodWords, platformName, signed, some, timeIn } from "./words";

const WORDS: Record<Show, string> = { buy: "Bought", sell: "Sold", expense: "Expenses", adjust: "Losses and corrections", not_received: "Not received", unknown: "Something missing" };

/** Everything that cost or brought in money, the newest first. */
export function Component() {
  const [params, setParams] = useAddress();
  const [typed, setTyped] = useAddressText();
  const [open, setOpen] = useState<{ entry: Entry; at: number } | null>(null);
  const [hasForm, setHasForm] = useState(false);
  const [asks, setAsks] = useState<"add" | "date">();
  const client = useQueryClient();
  // Sealed products lead here with the one that was sold, and get the reader back afterwards.
  const navigate = useNavigate();
  const sell = params.get("sell");
  const sold = useQuery({ ...productsQuery, enabled: sell !== null }).data?.find(({ product }) => product.id === sell)?.product;
  const show = SHOWS.find((one) => one === params.get("show")) ?? null;
  const filter: Filter = { show, platform: params.get("where"), seller: params.get("seller"), ...timeIn(params.get("from"), params.get("to")), q: params.get("q") ?? "" };
  const { data, error, refetch, hasNextPage, fetchNextPage, isFetchingNextPage, isPlaceholderData } = useInfiniteQuery(entriesQuery(filter));
  const set = (changes: Record<string, string | null>) => setParams((before) => {
    const next = new URLSearchParams(before);
    for (const [name, value] of Object.entries(changes)) if (value === null) next.delete(name); else next.set(name, value);
    return next;
  }, { replace: true, preventScrollReset: true });
  const clear = () => {
    setTyped("");
    setParams({}, { replace: true, preventScrollReset: true });
  };

  // The figures and notes stand above the filters and rows: they are shown once all of that is known.
  const bannersComing = useBannersComing();
  const arrived = useArrived(data === undefined && !error, bannersComing);
  const first = arrived ? data?.pages.at(-1) : undefined; // the newest figures
  const entries = data ? [...new Map(data.pages.flatMap((page) => page.entries).map((entry) => [entry.id, entry])).values()] : [];
  // With a form open in it, an entry stays until that is closed, also if another device deleted it.
  const isAway = open !== null && hasForm && data !== undefined && !entries.some(({ id }) => id === open.entry.id);
  if (isAway) entries.splice(open.at, 0, open.entry);
  const counts = first?.counts;
  const isFiltered = show !== null || filter.platform !== null || filter.from !== null || filter.to !== null || filter.seller !== null || filter.q !== "";
  const chips = SHOWS.filter((one) => ["buy", "sell", "expense"].includes(one) || one === show || (counts?.[one] ?? 0) > 0);
  const time: Period = { from: filter.from, to: filter.to };
  const isEmpty = first !== undefined && first.total === 0 && !isAway;
  const { data: known } = useQuery({ ...sellersQuery, enabled: filter.seller !== null });
  const seller = known?.sellers.find(({ id }) => id === filter.seller)?.name;
  const add = <Button look="main" onClick={() => setAsks("add")}><Icon name="plus" />Add entry</Button>;
  return (
    <Page
      title="Purchases and sales" isOld={isPlaceholderData}
      intro={first && <Figures totals={first.totals} />}
      actions={arrived && <div className="money-actions"><ButtonLink to="/import"><Icon name="file" />Import order</ButtonLink>{add}</div>}
    >
      {arrived && <Banners />}
      <OldOrdersNote count={counts?.not_moved ?? 0} />
      {arrived && (isFiltered || !isEmpty) && (
        <>
          <Chips label="Show">
            <Chip on={show === null} onChange={() => set({ show: null })}>Everything</Chip>
            {chips.map((one) => (
              <Chip key={one} on={show === one} onChange={(on) => set({ show: on ? one : null })}>
                {WORDS[one]}{(one === "not_received" || one === "unknown") && counts ? ` ${number(counts[one])}` : ""}
              </Chip>
            ))}
            {((first?.platforms.length ?? 0) > 0 || filter.platform !== null) && (
              <MenuChip
                label="Platform" on={filter.platform !== null}
                entries={[{ label: "All platforms", checked: filter.platform === null, onSelect: () => set({ where: null }) }, ...(first?.platforms ?? []).map((one) => ({ label: platformName(one), checked: one === filter.platform, onSelect: () => set({ where: one }) }))]}
              >{filter.platform ? platformName(filter.platform) : "Platform"}</MenuChip>
            )}
            {filter.seller !== null && <FilterChip label="Seller" value={seller ?? "One seller"} onOpen={() => void navigate("/money/sellers")} onClear={() => set({ seller: null })} />}
            <FilterChip label="Date" value={time.from || time.to ? periodWords(time) : undefined} onOpen={() => setAsks("date")} onClear={() => set({ from: null, to: null })} />
          </Chips>
          <div className="money-search"><SearchInput label="Search seller, order or card" value={typed} onChange={setTyped} /></div>
        </>
      )}
      {(time.from || time.to) && <p className="small">Money back counts on the date of the refund. Each order shows all its refunds.</p>}
      {first?.totals.filter(({ stated_difference: more }) => !isZero(more)).map(({ currency, stated_difference: more }) => (
        <p key={currency} className="small">{signed(more, currency)} of it stands only in totals that somebody entered, in no item. Profit and loss counts the items.</p>
      ))}
      {(first?.without_date ?? 0) > 0 && <p className="small">{some(first!.without_date, "entry", "entries")} without a date {first!.without_date === 1 ? "is" : "are"} not in this list.</p>}
      {error && !data ? !isTold(error) && (
        <Empty icon="warning" title="Purchases and sales could not be loaded" action={<Button look="main" onClick={() => void refetch()}>Try again</Button>}>Nothing is lost. {reasonOf(error)}</Empty>
      ) : !arrived || !data ? <LoadingRows label="Loading purchases and sales" /> : isEmpty ? (
        isFiltered ? <Empty icon="search" title="Nothing matches" action={<Button look="main" onClick={clear}>Clear filters</Button>} /> : (
          <Empty icon="money" title="No purchases yet" action={<div className="money-buttons"><ButtonLink to="/import">Import order</ButtonLink>{add}</div>}>An order from Cardmarket brings its cards along.</Empty>
        )
      ) : (
        <div className="money-rows">
          <KeptList
            label="Purchases and sales"
            count={entries.length}
            keyAt={(index) => entries[index]!.id}
            render={(index) => {
              const entry = entries[index]!;
              return <EntryItem key={entry.id} entry={entry} open={open?.entry.id === entry.id} onToggle={() => setOpen(open?.entry.id === entry.id ? null : { entry, at: index })} onForm={setHasForm} />;
            }}
          />
          {error && <Note kind="bad" action={<Button small onClick={() => void refetch()}>Try again</Button>}>This may not be the newest state. {reasonOf(error)}</Note>}
          {hasNextPage && <div className="money-more money-flush"><Button look="quiet" busy={isFetchingNextPage} onClick={() => void fetchNextPage()}>Show {some(Math.min(50, first!.total - entries.length + (isAway ? 1 : 0)), "older entry", "older entries")}</Button></div>}
        </div>
      )}
      <EntryForm open={asks === "add"} onClose={() => { setAsks(undefined); void client.invalidateQueries({ queryKey: ["purchases", "sale-options"], refetchType: "none" }); }} platforms={first?.platforms ?? []} />
      {sold && <EntryForm open sells={{ kind: "sealed", key: sold.id, game: "yugioh", label: sold.name }} onClose={() => void navigate(`/sealed?product=${encodeURIComponent(sold.id)}`, { replace: true })} platforms={first?.platforms ?? []} />}
      <Dates open={asks === "date"} time={time} onClose={() => setAsks(undefined)} onChoose={(next) => { set(next); setAsks(undefined); }} />
    </Page>
  );
}

/** One figure for each currency: amounts of two currencies are never added up. */
function Figures({ totals }: { totals: Schemas["CurrencyTotals"][] }) {
  const figures = totals.flatMap(({ currency, orders, bought, expenses, sold, money_back: back, without_price: missing }) => [
    (orders > 0 || !isZero(bought)) && { key: `${currency} bought`, value: amount(bought, currency), words: some(orders, "order"), look: undefined },
    !isZero(expenses) && { key: `${currency} expenses`, value: amount(expenses, currency), words: "expenses", look: undefined },
    !isZero(sold) && { key: `${currency} sold`, value: amount(sold, currency), words: "sold", look: "money-good" },
    !isZero(back) && { key: `${currency} back`, value: amount(back, currency), words: "money back", look: "money-good" },
    missing > 0 && { key: `${currency} missing`, value: number(missing), words: "without a price", look: "money-look" },
  ]).filter((one) => one !== false);
  return figures.length > 0 && <ul className="money-figures" aria-label="Figures">{figures.map(({ key, value, words, look }) => <li key={key}><b className={look}>{value}</b> {words}</li>)}</ul>;
}

/** From and to, both optional. */
export function Dates({ open, time, onClose, onChoose }: { open: boolean; time: Period; onClose: () => void; onChoose: (time: Period) => void }) {
  const form = useId();
  return (
    <Dialog open={open} onClose={onClose} title="Date" actions={<><Button onClick={onClose}>Cancel</Button><Button look="main" type="submit" form={form}>Show</Button></>}>
      <DatesForm id={form} time={time} onChoose={onChoose} />
    </Dialog>
  );
}

function DatesForm({ id, time, onChoose }: { id: string; time: Period; onChoose: (time: Period) => void }) {
  const from = useDay({ optional: true, start: time.from ?? undefined });
  const to = useDay({ optional: true, start: time.to ?? undefined, check: (day) => (from.value && day < from.value ? "This is before the first day" : undefined) });
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (fieldsReady(event.currentTarget, [from, to])) onChoose({ from: from.value, to: to.value });
  };
  return <form id={id} className="money-pair" noValidate onSubmit={submit}><DateField label="From" {...from.props} /><DateField label="To" {...to.props} /></form>;
}
