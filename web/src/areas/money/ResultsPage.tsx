import "../../ui/Table.css";
import "./money.css";

import { useQueries, useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";

import { cardAddress, setPicture } from "../../data/addresses";
import { dayNumber, pricesWords, today } from "../../data/money";
import { collectionName, collectionsQuery } from "../../data/openCollection";
import { Button, ButtonLink } from "../../ui/Button";
import { Fold } from "../../ui/Fold";
import { SearchInput } from "../../ui/Field";
import { Icon } from "../../ui/Icon";
import { Link } from "../../ui/Link";
import { Loading } from "../../ui/Loading";
import { MenuButton } from "../../ui/Menu";
import { Note } from "../../ui/Note";
import { Empty, Page } from "../../ui/Page";
import { Thumb } from "../../ui/Row";
import { useAddress } from "../../ui/useAddress";
import { useAddressText } from "../../ui/useAddressText";
import { useArrived } from "../../ui/useArrived";
import { Banners, useBannersComing } from "./Banners";
import { type Group, GROUPS, isTold, type Opening, openingsQuery, reasonOf, type ResultFilter, type ResultLine, type Results, resultsQuery, valueHistoryQuery } from "./data";
import { EntryForm } from "./EntryForm";
import { OldOrdersNote } from "./OldOrders";
import { OpeningAmount } from "./OpeningAmount";
import { Dates } from "./PurchasesPage";
import { ValueChart } from "./ValueChart";
import { ALL_TIME, amount, besides, centsOf, copies, dayWords, type Figure, figuresOf, isZero, lineWords, lookOf, number, partWords, periodWords, putInByMonth, type Scope, signed, some, sum, textOf, timeIn, valueByDay, yearPeriod } from "./words";

const negative = (value: string | null): string | null => (value === null ? null : textOf(-centsOf(value)!));

/** What the hobby cost, what it is worth, and where the difference comes from. */
export function Component() {
  const [params, setParams] = useAddress();
  const [asks, setAsks] = useState<"add" | "date" | "opening">();
  const [opening, setOpening] = useState<{ totals: ResultLine; collection: string | null }>(); // what the window was opened for
  const { data: files = [], isPending: noFilesYet } = useQuery(collectionsQuery);
  const chosen = params.get("collection");
  const collection = chosen !== null && (files.length === 0 || files.includes(chosen)) ? chosen : null;
  // Money, sealed products and openings belong to no collection, and what lies in one now to no time. So one collection
  // shows only its own cards, and nothing beside them that is counted for all.
  const filter: ResultFilter = { ...(collection === null ? timeIn(params.get("from"), params.get("to")) : ALL_TIME), collection };
  const { data, error, refetch, isPlaceholderData } = useQuery(resultsQuery("area", filter));
  const set = (changes: Record<string, string | null>) => setParams((before) => {
    const next = new URLSearchParams(before);
    for (const [name, value] of Object.entries(changes)) if (value === null) next.delete(name); else next.set(name, value);
    return next;
  }, { replace: true, preventScrollReset: true });
  // All that stands above a button: it would push it down if it came later.
  const bannersComing = useBannersComing();
  const openings = useQuery(openingsQuery);
  // Only after the results, as the chart asked for them: with many collections they would hold the results back.
  const histories = useQueries({ queries: (data === undefined ? [] : filter.collection === null ? files : [filter.collection]).map((file) => valueHistoryQuery(file)) });
  const arrived = useArrived(noFilesYet, data === undefined && !error, bannersComing, openings.isPending, histories.some((one) => one.isPending));
  const time = { from: filter.from, to: filter.to };
  const isAll = time.from === null && time.to === null;
  const scope: Scope = collection !== null ? "held" : isAll ? "all" : "time";
  const close = () => setAsks(undefined);
  const thisYear = Number(today().slice(0, 4));
  const firstYear = Number(data?.timeline[0]?.month.slice(0, 4) ?? thisYear);
  const years = Array.from({ length: Math.min(12, Math.max(1, thisYear - firstYear + 1)) }, (_, at) => thisYear - at);
  const words = periodWords(time);
  const add = <Button look="main" onClick={() => setAsks("add")}><Icon name="plus" />Add entry</Button>;
  const actions = arrived && (
    <div className="money-actions">
      {files.length > 1 && (
        <MenuButton
          label={`Collection: ${filter.collection ? collectionName(filter.collection) : "All collections"}`}
          entries={[{ label: "All collections", checked: filter.collection === null, onSelect: () => set({ collection: null }) }, "line", ...files.map((file) => ({ label: collectionName(file), checked: file === filter.collection, onSelect: () => set({ collection: file, from: null, to: null, by: null, q: null }) }))]}
        >{filter.collection ? collectionName(filter.collection) : "All collections"}</MenuButton>
      )}
      {collection === null && <MenuButton
        label={`Time: ${words}`}
        entries={[
          { label: "All time", checked: isAll, onSelect: () => set(ALL_TIME) }, "line",
          ...years.map((year) => ({ label: `${year}`, checked: words === `${year}`, onSelect: () => set(yearPeriod(year)) })), "line",
          { label: "Other dates", icon: "calendar", onSelect: () => setAsks("date") },
        ]}
      >{words}</MenuButton>}
      {add}
    </div>
  );
  const isNothing = data !== undefined && scope === "all" && data.lines.length === 0;
  return (
    <Page title="Profit and loss" isOld={isPlaceholderData} intro={arrived && data && `${collection !== null ? collectionName(collection) : isAll ? "All years" : words}. ${pricesWords(data.prices_from, data.prices_to) ?? "No prices for what you hold"}.`} actions={actions}>
      {arrived && <Banners />}
      {error && !data ? !isTold(error) && (
        <Empty icon="warning" title="Profit and loss could not be loaded" action={<Button look="main" onClick={() => void refetch()}>Try again</Button>}>Nothing is lost. {reasonOf(error)}</Empty>
      ) : !arrived || !data ? <Loading lines={8} label="Loading profit and loss" /> : isNothing ? (
        <Empty icon="money" title="No purchases or sales yet" action={<div className="money-buttons"><ButtonLink to="/import">Import order</ButtonLink>{add}</div>}>With them you see here whether your cards earned money.</Empty>
      ) : (
        <>
          {collection !== null && <Note action={<Button look="quiet" small onClick={() => set({ collection: null })}>All collections</Button>}>Money paid and received, sealed products and openings belong to no collection. They stand under All collections.</Note>}
          <Panels results={data} scope={scope} />
          <Notes results={data} scope={scope} time={time} onOpening={() => { setOpening({ totals: data.totals, collection: filter.collection }); setAsks("opening"); }} />
          <Course results={data} filter={filter} files={files} title={isAll ? "" : `, ${words}`} />
          <div className="money-columns">
            <Lines filter={filter} areas={data} scope={scope} />
            {collection === null && <Openings filter={filter} />}
          </div>
        </>
      )}
      {error && data && <Note kind="bad" action={<Button small onClick={() => void refetch()}>Try again</Button>}>This may not be the newest state. {reasonOf(error)}</Note>}
      {/* Not among the figures: they change or are away for a moment, and the window would begin anew for all collections. */}
      {opening && <OpeningAmount open={asks === "opening"} {...opening} onClose={close} />}
      <EntryForm open={asks === "add"} onClose={close} />
      <Dates open={asks === "date"} time={time} onClose={close} onChoose={(next) => { set(next); close(); }} />
    </Page>
  );
}

/** What is missing in a figure stands at the figure. */
const Marks = ({ of: { marks } }: { of: Figure }) => marks.map((mark) => <small key={mark}>{mark}</small>);

function Panels({ results: { totals, lines }, scope }: { results: Results; scope: Scope }) {
  if (scope === "held") {
    const [cost, value, result] = figuresOf(totals, scope);
    return (
      <div className="money-panels">
        <section aria-labelledby="money-held">
          <h2 id="money-held">Value of these cards</h2>
          <p className={value.value === null ? "money-big money-unknown" : "money-big"}>{amount(value.value)}</p>
          <dl>
            <div><dt>{copies(totals.copies_held)} cost<Marks of={cost} /></dt><dd>{amount(cost.value)}</dd></div>
            <div><dt>Worth more or less than that<Marks of={result} /></dt><dd className={lookOf(result.value)}>{signed(result.value)}</dd></div>
          </dl>
        </section>
      </div>
    );
  }
  const [paid, received] = figuresOf(totals, "time");
  const net = paid.value === null || received.value === null ? null : sum([received.value ?? null, negative(paid.value ?? null)]);
  const sealed = lines.find(({ key }) => key === "sealed");
  const cards = lines.filter(({ key }) => key === "single" || key === "opened").filter(({ copies_held: held }) => held > 0);
  const known = cards.flatMap(({ held_value: value }) => (value === null ? [] : [value]));
  const fees = totals.sale_fees;
  const unpriced = cards.reduce((all, line) => all + line.unknown.value_held, 0);
  const cardValue: Figure = { value: cards.length > 0 && known.length === 0 ? null : sum(known), marks: known.length > 0 && unpriced > 0 ? [`${number(unpriced)} without a price today`] : [] };
  const sealedValue = sealed && figuresOf(sealed, "held")[1];
  return (
    <div className="money-panels">
      <section aria-labelledby="money-flow">
        <h2 id="money-flow">{scope === "all" ? "Money in and out so far" : "Money in and out"}</h2>
        <p className={net === null ? "money-big money-unknown" : "money-big"}>{amount(net)}</p>
        <dl>
          <div><dt>Sold and paid back{fees !== null && !isZero(fees) && `, after ${amount(fees)} fees and postage`}<Marks of={received} /></dt><dd>{signed(received.value)}</dd></div>
          <div><dt>Paid{totals.of_which_opening_amount !== null && !isZero(totals.of_which_opening_amount) && `, of it ${amount(totals.of_which_opening_amount)} estimated`}<Marks of={paid} /></dt><dd>{amount(negative(paid.value ?? null))}</dd></div>
        </dl>
      </section>
      <section aria-labelledby="money-held">
        <h2 id="money-held">Value you still hold</h2>
        <p className={totals.held_value === null ? "money-big money-unknown" : "money-big"}>{amount(totals.held_value)}</p>
        <dl>
          <div><dt>Cards<Marks of={cardValue} /></dt><dd>{amount(cardValue.value)}</dd></div>
          {sealed && sealedValue && sealed.copies_held + sealed.packs_left > 0 && <div><dt>Sealed products and closed packs<Marks of={sealedValue} /></dt><dd>{amount(sealedValue.value)}</dd></div>}
        </dl>
      </section>
    </div>
  );
}

/** Whether it was worth it, in one sentence. The figures come from the same place as the table. */
function Sentence({ totals, scope }: { totals: ResultLine; scope: Scope }) {
  const { value: result, marks } = figuresOf(totals, scope)[2];
  if (scope === "all") {
    if (result === null || result === undefined) {
      return <p>Whether you are ahead is not known yet: {totals.held_value === null && totals.copies_held + totals.packs_left > 0 ? "there are no prices for what you hold" : "nobody recorded what these cards had cost"}.</p>;
    }
    const isBehind = Number(result) < 0;
    return <p>If you sold everything at today’s prices, you would be {isBehind ? "behind" : "ahead"} by <b className={lookOf(result)}>{amount(textOf(Math.abs(centsOf(result)!)))}</b>{totals.provisional && " so far"}, before selling fees{marks.includes("not complete") && ". What is not known is not counted"}.</p>;
  }
  const lost = totals.lost_result;
  return (
    <p>
      {result === undefined ? "Nothing was sold in this time." : result === null ? `What the sales of this time earned is not known: ${totals.unknown.copies_sold >= totals.copies_sold ? "nobody recorded what these cards had cost" : "an exchange rate is missing"}.` : isZero(result) ? "Sales of this time brought in exactly what these cards had cost." : (
        <>Sales of this time {Number(result) > 0 ? "earned" : "brought in"} <b className={lookOf(result)}>{amount(textOf(Math.abs(centsOf(result)!)))} {Number(result) > 0 ? "more" : "less"}</b> than these cards had cost{marks.length > 0 && ", as far as both are known"}.</>
      )}
      {lost === null ? " What was lost or damaged had no known cost." : !isZero(lost) && <> Lost, damaged or never arrived: <b className={lookOf(lost)}>{signed(lost)}</b>.</>}
      {" "}What you still hold belongs to no time.
    </p>
  );
}

function Notes({ results: { totals, notes }, scope, time, onOpening }: { results: Results; scope: Scope; time: { from: string | null; to: string | null }; onOpening: () => void }) {
  const { unknown, provisional } = totals;
  const missing = unknown.money_out + unknown.money_in;
  const running = useQuery(openingsQuery).data?.filter(({ status }) => status === "running").length ?? 0;
  const held = unknown.copies_held;
  const address = new URLSearchParams({ show: "unknown", ...(time.from && { from: time.from }), ...(time.to && { to: time.to }) });
  return (
    <div className="money-form">
      {scope !== "held" && <Sentence totals={totals} scope={scope} />}
      {scope === "all" && provisional && totals.held_value !== null && running > 0 && <p className="small">So far, because {some(running, "opening")} {running === 1 ? "is" : "are"} not finished. Cards that are recorded later can only add value.</p>}
      {held > 0 && scope !== "time" && (
        <Note action={<Button look="quiet" small onClick={onOpening}>Add opening amount</Button>}>
          <b>{copies(held)}{totals.held_value_unknown_cost !== null && ` worth ${amount(totals.held_value_unknown_cost)}`} {held === 1 ? "is" : "are"} not counted</b> because nobody recorded what {held === 1 ? "it" : "they"} cost.
        </Note>
      )}
      {missing > 0 && <Note kind="warn" action={<ButtonLink small to={`/money/purchases?${address}`}>Show them</ButtonLink>}><b>{missing === 1 ? "1 price or exchange rate is" : `${number(missing)} prices or exchange rates are`} missing.</b> The figures hold only what is known.</Note>}
      {unknown.value_held > 0 && scope !== "time" && <p className="small">{copies(unknown.value_held)} without a price today {unknown.value_held === 1 ? "is" : "are"} not in the value.</p>}
      {notes.filter((note) => !/older orders? (is|are)/.test(note)).map((note) => <Note key={note}>{note.replaceAll(".json", "")}</Note>)}
      {scope !== "held" && <OldOrdersNote count={Number(/^(\d+) older orders? /.exec(notes.find((note) => /older orders? (is|are)/.test(note)) ?? "")?.[1] ?? 0)} />}
    </div>
  );
}

/** The value of the cards over time beside what was put in. */
function Course({ results, filter, files, title }: { results: Results; filter: ResultFilter; files: readonly string[]; title: string }) {
  const shown = filter.collection === null ? files : [filter.collection];
  const histories = useQueries({ queries: shown.map((file) => valueHistoryQuery(file)) });
  const loaded = histories.every(({ data }) => data !== undefined);
  const isOne = filter.collection !== null;
  const { timeline } = results;
  const [first, last] = [filter.from ? dayNumber(filter.from) : -Infinity, Math.min(filter.to ? dayNumber(filter.to) : Infinity, dayNumber(today()))];
  const inTime = <P extends { day: number }>(points: P[]) => points.filter(({ day }) => day >= first && day <= last);
  const value = inTime(valueByDay(histories.map(({ data }) => data?.points ?? [])));
  const unproven = histories.flatMap(({ data }) => data?.open_versions ?? []);
  const putIn = isOne ? [] : inTime(putInByMonth(timeline));
  const days = [...value, ...putIn].map(({ day }) => day);
  const failed = histories.some(({ error, data }) => error && !data);
  return (
    <section className="money-form" aria-labelledby="money-course">
      <div>
        <h2 id="money-course">{isOne ? "Value over time" : `Value and money put in${title}`}</h2>
        <small>Cards at the prices of each day, without sealed products.{!isOne && " Put in: paid less received, by month."}</small>
      </div>
      {failed ? <Note kind="bad" action={<Button small onClick={() => histories.forEach((one) => void one.refetch())}>Try again</Button>}>The value over time could not be loaded.</Note>
        : !loaded ? <span className="money-chart-place bone" aria-hidden="true" />
          : days.length < 2 ? <p className="small">{last < dayNumber(today()) ? "No value was recorded in this time." : "The value is recorded once a day. The line starts tomorrow."}</p>
            : <ValueChart value={value} putIn={putIn} from={Math.min(...days)} to={Math.max(...days)} />}
      {unproven.length > 0 && <Unproven lines={unproven} />}
    </section>
  );
}

const FIRST = 20; // lines of open versions before somebody asks for all

/** Cards whose version at Cardmarket nobody has proven, each with the page where it can be chosen. */
function Unproven({ lines }: { lines: readonly { card_id: number; name: string; set_code: string; rarity: string; copies: number }[] }) {
  const count = lines.reduce((all, line) => all + line.copies, 0);
  const merged = new Map<string, (typeof lines)[number]>(); // the same printing in several collections is one line
  for (const line of lines) {
    const key = `${line.card_id}\n${line.set_code}\n${line.rarity}`;
    merged.set(key, { ...line, copies: line.copies + (merged.get(key)?.copies ?? 0) });
  }
  const [all, setAll] = useState(false);
  const shown = all ? [...merged] : [...merged].slice(0, FIRST);
  return (
    <Fold title={<>{number(count)} {count === 1 ? "card has" : "cards have"} no confirmed version<small>{count === 1 ? "It counts" : "They count"} with the cheapest one.</small></>}>
      <ul className="money-bullets">
        {shown.map(([key, line]) => <li key={key}><Link to={cardAddress(line.card_id, { code: line.set_code, rarity: line.rarity })}>{line.name}</Link><small>{[line.set_code, line.rarity, line.copies > 1 && `×${line.copies}`].filter(Boolean).join(", ")}</small></li>)}
      </ul>
      {shown.length < merged.size && <Button small look="quiet" onClick={() => setAll(true)}>Show all {number(merged.size)}</Button>}
    </Fold>
  );
}

const BY: Record<Group, string> = { area: "By kind", product: "By product", opening: "By opening", set: "By set", item: "By card", month: "By month" };
const AREA: Record<string, string> = { single: "Single cards", opened: "Opened products", sealed: "Sealed products and closed packs", accessory: "Sleeves and accessories", expense: "Other expenses", order: "Postage waiting for a price" };
const ORDER = Object.keys(AREA);
const month = new Intl.DateTimeFormat("en-GB", { month: "long", year: "numeric", timeZone: "UTC" });
const labelOf = (by: Group, line: ResultLine): string =>
  AREA[line.key] ?? (by === "month" ? (line.key === "today" ? "Held today" : month.format(new Date(`${line.key}-01T00:00:00Z`))) : line.item ? lineWords({ item: line.item, label: line.label }).name : line.label);

/** What can be asked of the cards in one collection. */
const OF_CARDS: readonly Group[] = ["area", "set", "item"];

const HEADINGS: Record<Scope, readonly string[]> = {
  all: ["Paid for", "Paid", "Now or sold", "Result"], time: ["Paid for", "Paid", "Received", "Profit from sales"], held: ["Cards", "Cost", "Worth today", "Difference"],
};

function Lines({ filter, areas, scope }: { filter: ResultFilter; areas: Results; scope: Scope }) {
  const [params, setParams] = useAddress();
  const groups = scope === "held" ? OF_CARDS : GROUPS;
  const by = groups.find((one) => one === params.get("by")) ?? "area";
  const [typed, setTyped] = useAddressText();
  const [limit, setLimit] = useState(25);
  const q = by === "area" || by === "month" ? "" : (params.get("q") ?? "");
  const grouped = useQuery({ ...resultsQuery(by, filter, q, limit), enabled: by !== "area" });
  const data = by === "area" ? areas : grouped.data;
  const choose = (next: Group) => {
    setLimit(25);
    setParams((before) => {
      const address = new URLSearchParams(before);
      if (next === "area") address.delete("by"); else address.set("by", next);
      address.delete("q");
      return address;
    }, { replace: true, preventScrollReset: true });
  };
  // What is held now belongs to no month and to no other time, so there only the money of that time is compared.
  const compared: Scope = scope === "all" && by === "month" ? "time" : scope;
  const rows = (data?.lines ?? []).filter((line) => by !== "month" || line.key !== "today");
  if (by === "area") rows.sort((a, b) => ORDER.indexOf(a.key) - ORDER.indexOf(b.key));
  const cells = (line: ResultLine) => figuresOf(line, compared).map((figure, at) => (
    <td key={at} className={`num ${at === 2 ? (lookOf(figure.value) ?? "") : ""}`}>
      {figure.value === null ? <span className="money-unknown">not known</span> : figure.value !== undefined && (at === 2 ? signed(figure.value) : amount(figure.value))}
      <Marks of={figure} />
    </td>
  ));
  const totals = data?.totals;
  const inside = areas.totals.of_which_shipping_fees;
  return (
    <section className="money-form" aria-labelledby="money-where">
      <div className="money-line-head">
        <h2 id="money-where">{scope === "held" ? "What lies in it" : "Where the money went"}</h2>
        <MenuButton small label={`Group: ${BY[by]}`} entries={groups.map((one) => ({ label: BY[one], checked: one === by, onSelect: () => choose(one) }))}>{BY[by]}</MenuButton>
      </div>
      {by !== "area" && by !== "month" && <SearchInput label="Search in this list" value={typed} onChange={(text) => { setLimit(25); setTyped(text); }} />}
      {!data ? (grouped.error ? <Note kind="bad" action={<Button small onClick={() => void grouped.refetch()}>Try again</Button>}>This list could not be loaded. {reasonOf(grouped.error)}</Note> : <Loading lines={5} label="Loading the list" />) : rows.length === 0 ? <p className="small">{q ? "Nothing matches." : "Nothing in this time."}</p> : (
        <table className="money-table" aria-labelledby="money-where">
          <thead><tr>{HEADINGS[compared].map((heading, at) => <th key={heading} scope="col" className={at > 0 ? "num" : undefined}>{by === "month" && at === 0 ? "Month" : heading}</th>)}</tr></thead>
          <tbody>{rows.map((line) => <tr key={line.key}><th scope="row">{line.item?.kind === "card" ? <Link to={`/cards/${line.item.key.split("/")[0]}`}>{labelOf(by, line)}</Link> : labelOf(by, line)}{line.item?.kind === "card" && <small>{lineWords({ item: line.item, label: line.label }).code}</small>}</th>{cells(line)}</tr>)}</tbody>
          {totals && <tfoot><tr><th scope="row">Total</th>{cells(totals)}</tr></tfoot>}
        </table>
      )}
      {data && data.total > data.lines.length && <div className="money-flush"><Button look="quiet" small busy={grouped.isFetching} onClick={() => setLimit(limit + 50)}>Show {number(Math.min(50, data.total - data.lines.length))} more</Button></div>}
      {compared === "all" && data && <Adds totals={data.totals} />}
      {scope !== "held" && inside !== null && !isZero(inside) && <p className="small">Postage and fees of {amount(inside)} are inside these costs, shared by the value of each item. Selling fees and postage are taken off the sales.</p>}
    </section>
  );
}

/** What the total needs besides its columns, so that everybody can add it up. */
function Adds({ totals }: { totals: ResultLine }) {
  const parts = figuresOf(totals, "all")[2].value === null ? [] : besides(totals);
  return parts.length > 0 && <p className="small">Result: now or sold, less paid. Also in it: {parts.map(partWords).join(", ")}.</p>;
}

const OPENINGS = 5;

function Openings({ filter: { from, to } }: { filter: ResultFilter }) {
  const { data, error, refetch } = useQuery(openingsQuery);
  const [all, setAll] = useState(false);
  const shown = useMemo(() => (data ?? []).filter(({ opened_on: day }) => (!from || day >= from) && (!to || day <= to)).toSorted((a, b) => (a.opened_on < b.opened_on ? 1 : -1)), [data, from, to]);
  if (error && !data) return <Note kind="bad" action={<Button small onClick={() => void refetch()}>Try again</Button>}>The openings could not be loaded. {reasonOf(error)}</Note>;
  if (shown.length === 0) return null;
  const seen = all ? shown : shown.slice(0, OPENINGS);
  const most = Math.max(1, ...seen.flatMap((one) => [centsOf(paidOf(one)) ?? 0, centsOf(one.result.pulled_value) ?? 0]));
  return (
    <section className="money-form" aria-labelledby="money-openings">
      <h2 id="money-openings">Was it worth opening?</h2>
      <ul className="money-openings">{seen.map((one) => <Opened key={one.id} opening={one} most={most} />)}</ul>
      {seen.some(({ status }) => status === "running") && <p className="small">Only full packs are compared while cards are missing.</p>}
      <div className="money-buttons">
        {shown.length > seen.length && <Button look="quiet" small onClick={() => setAll(true)}>{number(shown.length - seen.length)} more</Button>}
        <Link to="/sealed">All products</Link>
      </div>
    </section>
  );
}

/** While no pack is full there is nothing to compare: what the whole product cost. */
const isOpenYet = ({ status, result }: Opening): boolean => status === "running" && (result.difference === null || (isZero(result.opened_packs_cost) && isZero(result.pulled_value)));
const paidOf = (opening: Opening): string | null => (isOpenYet(opening) ? opening.cost.total : (opening.result.opened_packs_cost ?? opening.cost.total));

function Opened({ opening, most }: { opening: Opening; most: number }) {
  const { name, cards, status, result, set_codes: codes, opened_on: day } = opening;
  const paid = paidOf(opening);
  const isRunning = status === "running";
  const { difference, pulled_value: worth } = result;
  const look = isRunning ? undefined : lookOf(difference);
  const width = (value: string | null) => `${Math.min(100, ((centsOf(value) ?? 0) / most) * 100)}%`;
  return (
    <li>
      <Thumb picture={codes[0] ? setPicture(codes[0]) : undefined} icon="sealed" />
      <div className="money-opened">
        <b>{name}</b>
        <small>{dayWords(day)}. Paid {amount(paid)}, cards worth {amount(worth)}{isRunning && `, ${number(cards.recorded)}${cards.expected !== null ? ` of ${number(cards.expected)}` : ""} cards recorded`}</small>
        <span className="money-bars" aria-hidden="true"><i style={{ width: width(paid) }} /><i className={look ?? "money-bar"} style={{ width: width(worth) }} /></span>
      </div>
      <span className={`num ${look ?? ""}`}>{isOpenYet(opening) ? "open" : signed(difference)}{isRunning && !isOpenYet(opening) && <small>so far</small>}</span>
    </li>
  );
}
