import "../../ui/Table.css";
import "./money.css";

import { useQueries, useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { useSearchParams } from "react-router";

import { messageOf } from "../../api/errors";
import { setPicture } from "../../data/addresses";
import { dayNumber, today } from "../../data/money";
import { collectionName, collectionsQuery } from "../../data/openCollection";
import { Button, ButtonLink } from "../../ui/Button";
import { SearchInput } from "../../ui/Field";
import { Icon } from "../../ui/Icon";
import { Link } from "../../ui/Link";
import { Loading } from "../../ui/Loading";
import { MenuButton } from "../../ui/Menu";
import { Note } from "../../ui/Note";
import { Empty, Page } from "../../ui/Page";
import { Thumb } from "../../ui/Row";
import { useAddressText } from "../../ui/useAddressText";
import { Banners } from "./Banners";
import { type Group, GROUPS, openingsQuery, type Opening, type ResultFilter, type ResultLine, type Results, resultsQuery, valueHistoryQuery } from "./data";
import { EntryForm } from "./EntryForm";
import { OldOrdersNote } from "./OldOrders";
import { OpeningAmount } from "./OpeningAmount";
import { Dates } from "./PurchasesPage";
import { ValueChart } from "./ValueChart";
import { ALL_TIME, amount, centsOf, copies, dayIn, dayWords, heldWithoutCost, isZero, lineWords, lookOf, number, periodWords, putInByMonth, signed, some, sum, textOf, valueByDay, yearPeriod } from "./words";

const negative = (value: string | null): string | null => (value === null ? null : textOf(-centsOf(value)!));

/** What the hobby cost, what it is worth, and where the difference comes from. */
export function Component() {
  const [params, setParams] = useSearchParams();
  const [asks, setAsks] = useState<"add" | "date" | "opening">();
  const { data: files = [] } = useQuery(collectionsQuery);
  const chosen = params.get("collection");
  const filter: ResultFilter = { from: dayIn(params.get("from")), to: dayIn(params.get("to")), collection: chosen !== null && (files.length === 0 || files.includes(chosen)) ? chosen : null };
  const { data, error, refetch, isPlaceholderData } = useQuery(resultsQuery("area", filter));
  const set = (changes: Record<string, string | null>) => setParams((before) => {
    const next = new URLSearchParams(before);
    for (const [name, value] of Object.entries(changes)) if (value === null) next.delete(name); else next.set(name, value);
    return next;
  }, { replace: true, preventScrollReset: true });
  const time = { from: filter.from, to: filter.to };
  const isAll = time.from === null && time.to === null;
  const close = () => setAsks(undefined);
  const thisYear = Number(today().slice(0, 4));
  const firstYear = Number(data?.timeline[0]?.month.slice(0, 4) ?? thisYear);
  const years = Array.from({ length: Math.min(12, Math.max(1, thisYear - firstYear + 1)) }, (_, at) => thisYear - at);
  const words = periodWords(time);
  const add = <Button look="main" onClick={() => setAsks("add")}><Icon name="plus" />Add entry</Button>;
  const actions = (
    <div className="money-actions">
      {files.length > 1 && (
        <MenuButton
          label={`Collection: ${filter.collection ? collectionName(filter.collection) : "All collections"}`}
          entries={[{ label: "All collections", checked: filter.collection === null, onSelect: () => set({ collection: null }) }, "line", ...files.map((file) => ({ label: collectionName(file), checked: file === filter.collection, onSelect: () => set({ collection: file }) }))]}
        >{filter.collection ? collectionName(filter.collection) : "All collections"}</MenuButton>
      )}
      <MenuButton
        label={`Time: ${words}`}
        entries={[
          { label: "All time", checked: isAll, onSelect: () => set(ALL_TIME) }, "line",
          ...years.map((year) => ({ label: `${year}`, checked: words === `${year}`, onSelect: () => set(yearPeriod(year)) })), "line",
          { label: "Other dates", icon: "calendar", onSelect: () => setAsks("date") },
        ]}
      >{words}</MenuButton>
      {add}
    </div>
  );
  const isNothing = data !== undefined && isAll && data.lines.length === 0;
  return (
    <Page title="Profit and loss" isOld={isPlaceholderData} intro={data && `${isAll ? "All years" : words}. Prices of ${dayWords(data.as_of)}.`} actions={actions}>
      <Banners />
      {error && !data ? (
        <Empty icon="warning" title="Profit and loss could not be loaded" action={<Button look="main" onClick={() => void refetch()}>Try again</Button>}>Nothing is lost. {messageOf(error)}</Empty>
      ) : !data ? <Loading lines={8} label="Loading profit and loss" /> : isNothing ? (
        <Empty icon="money" title="No purchases or sales yet" action={<div className="money-buttons"><ButtonLink to="/import">Import order</ButtonLink>{add}</div>}>With them you see here whether your cards earned money.</Empty>
      ) : (
        <>
          <Panels results={data} isAll={isAll} />
          <Notes results={data} isAll={isAll} onOpening={() => setAsks("opening")} onEverything={() => set({ collection: null })} />
          <Course results={data} filter={filter} files={files} title={isAll ? "" : `, ${words}`} />
          <div className="money-columns">
            <Lines filter={filter} areas={data} isAll={isAll} />
            <Openings filter={filter} />
          </div>
          {heldWithoutCost(data.totals) > 0 && <OpeningAmount open={asks === "opening"} totals={data.totals} collection={filter.collection} onClose={close} />}
        </>
      )}
      {error && data && <Note kind="bad" action={<Button small onClick={() => void refetch()}>Try again</Button>}>This may not be the newest state. {messageOf(error)}</Note>}
      <EntryForm open={asks === "add"} onClose={close} />
      <Dates open={asks === "date"} time={time} onClose={close} onChoose={(next) => { set(next); close(); }} />
    </Page>
  );
}

function Panels({ results: { totals, lines }, isAll }: { results: Results; isAll: boolean }) {
  const net = sum([totals.money_in, negative(totals.money_out)]);
  const sealed = lines.find(({ key }) => key === "sealed")?.held_value ?? null;
  const cards = lines.filter(({ key }) => key === "single" || key === "opened").map(({ held_value: value }) => value);
  const knownCards = cards.filter((value) => value !== null);
  const fees = totals.sale_fees;
  return (
    <div className="money-panels">
      <section aria-labelledby="money-flow">
        <h2 id="money-flow">{isAll ? "Money in and out so far" : "Money in and out"}</h2>
        <p className={net === null ? "money-big money-unknown" : "money-big"}>{amount(net)}</p>
        <dl>
          <div><dt>Sold{fees !== null && !isZero(fees) && `, after ${amount(fees)} fees and postage`}</dt><dd>{signed(totals.money_in)}</dd></div>
          <div><dt>Paid{totals.of_which_opening_amount !== null && !isZero(totals.of_which_opening_amount) && `, of it ${amount(totals.of_which_opening_amount)} estimated`}</dt><dd>{amount(negative(totals.money_out))}</dd></div>
        </dl>
      </section>
      <section aria-labelledby="money-held">
        <h2 id="money-held">Value you still hold</h2>
        <p className={totals.held_value === null ? "money-big money-unknown" : "money-big"}>{amount(totals.held_value)}</p>
        <dl>
          <div><dt>Cards</dt><dd>{amount(knownCards.length < cards.length && isZero(sum(knownCards)) ? null : sum(knownCards))}</dd></div>
          {sealed !== null && <div><dt>Sealed products and closed packs</dt><dd>{amount(sealed)}</dd></div>}
        </dl>
      </section>
    </div>
  );
}

function Notes({ results, isAll, onOpening, onEverything }: { results: Results; isAll: boolean; onOpening: () => void; onEverything: () => void }) {
  const { totals, notes } = results;
  const { unknown, result, provisional } = totals;
  const held = heldWithoutCost(totals);
  const missing = unknown.money_out - unknown.money_out_no_collection + unknown.money_in;
  const elsewhere = unknown.copies_held_no_collection + unknown.money_out_no_collection > 0;
  const running = useQuery(openingsQuery).data?.filter(({ status }) => status === "running").length ?? 0;
  const ahead = result === null ? undefined : Number(result) < 0 ? "behind" : "ahead";
  return (
    <div className="money-form">
      {isAll ? (totals.held_value === null ? <p>Whether you are ahead is not known yet: there are no prices for what you hold.</p> : result === null ? <p>Whether you are ahead is not known yet: the costs of these cards are missing.</p> : (
        <p>If you sold everything at today’s prices, you would be {ahead} by <b className={lookOf(result)}>{amount(textOf(Math.abs(centsOf(result)!)))}</b>{provisional && " so far"}, before selling fees.</p>
      )) : <p>Sales of this time earned <b className={lookOf(totals.realized)}>{signed(totals.realized ?? "0.00")}</b> more than these cards had cost. What you still hold belongs to no time.</p>}
      {isAll && provisional && totals.held_value !== null && running > 0 && <p className="small">So far, because {some(running, "opening")} {running === 1 ? "is" : "are"} not finished. Cards that are recorded later can only add value.</p>}
      {held > 0 && (
        <Note action={<Button look="quiet" small onClick={onOpening}>Add opening amount</Button>}>
          <b>{copies(held)}{totals.held_value_unknown_cost !== null && held === unknown.copies_held && ` worth ${amount(totals.held_value_unknown_cost)}`} {held === 1 ? "is" : "are"} not counted</b> because nobody recorded what they cost.
        </Note>
      )}
      {missing > 0 && <Note kind="warn" action={<ButtonLink small to="/money/purchases?show=unknown">Show them</ButtonLink>}><b>{some(missing, "price")} or exchange rates are missing.</b> The figures hold only what is known.</Note>}
      {elsewhere && <Note action={<Button look="quiet" small onClick={onEverything}>All collections</Button>}>Something without a price belongs to no collection.</Note>}
      {unknown.value_held > 0 && <p className="small">{copies(unknown.value_held)} without a price today {unknown.value_held === 1 ? "is" : "are"} not in the value.</p>}
      {notes.filter((note) => !/older orders? (is|are)/.test(note)).map((note) => <Note key={note}>{note.replaceAll(".json", "")}</Note>)}
      <OldOrdersNote count={Number(/^(\d+) older orders? /.exec(notes.find((note) => /older orders? (is|are)/.test(note)) ?? "")?.[1] ?? 0)} />
    </div>
  );
}

/** The value of the cards over time beside what was put in. */
function Course({ results, filter, files, title }: { results: Results; filter: ResultFilter; files: readonly string[]; title: string }) {
  const shown = filter.collection === null ? files : [filter.collection];
  const histories = useQueries({ queries: shown.map((file) => valueHistoryQuery(file)) });
  const loaded = histories.every(({ data }) => data !== undefined);
  const { timeline } = results;
  const [first, last] = [filter.from ? dayNumber(filter.from) : -Infinity, Math.min(filter.to ? dayNumber(filter.to) : Infinity, dayNumber(today()))];
  const inTime = <P extends { day: number }>(points: P[]) => points.filter(({ day }) => day >= first && day <= last);
  const value = inTime(valueByDay(histories.map(({ data = [] }) => data)));
  const putIn = inTime(putInByMonth(timeline));
  const days = [...value, ...putIn].map(({ day }) => day);
  const failed = histories.some(({ error, data }) => error && !data);
  return (
    <section className="money-form" aria-labelledby="money-course">
      <div>
        <h2 id="money-course">Value and money put in{title}</h2>
        <small>Cards at the prices of each day, without sealed products. Put in: paid less received, by month.</small>
      </div>
      {failed ? <Note kind="bad" action={<Button small onClick={() => histories.forEach((one) => void one.refetch())}>Try again</Button>}>The value over time could not be loaded.</Note>
        : !loaded ? <span className="money-chart-place bone" aria-hidden="true" />
          : days.length < 2 ? <p className="small">The value is recorded once a day. The line starts tomorrow.</p>
            : <ValueChart value={value} putIn={putIn} from={Math.min(...days)} to={Math.max(...days)} />}
    </section>
  );
}

const BY: Record<Group, string> = { area: "By kind", product: "By product", opening: "By opening", set: "By set", item: "By card", month: "By month" };
const AREA: Record<string, string> = { single: "Single cards", opened: "Opened products", sealed: "Sealed products and closed packs", accessory: "Sleeves and accessories", expense: "Other expenses", order: "Postage waiting for a price" };
const ORDER = Object.keys(AREA);
const month = new Intl.DateTimeFormat("en-GB", { month: "long", year: "numeric", timeZone: "UTC" });
const labelOf = (by: Group, line: ResultLine): string =>
  AREA[line.key] ?? (by === "month" ? (line.key === "today" ? "Held today" : month.format(new Date(`${line.key}-01T00:00:00Z`))) : line.item ? lineWords({ item: line.item, label: line.label }).name : line.label);

function Lines({ filter, areas, isAll }: { filter: ResultFilter; areas: Results; isAll: boolean }) {
  const [params, setParams] = useSearchParams();
  const by = GROUPS.find((one) => one === params.get("by")) ?? "area";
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
  const isWhole = isAll && by !== "month";
  const rows = (data?.lines ?? []).filter((line) => by !== "month" || line.key !== "today");
  if (by === "area") rows.sort((a, b) => ORDER.indexOf(a.key) - ORDER.indexOf(b.key));
  const cells = (line: ResultLine) => {
    const sold = sum([line.money_in ?? "0.00", negative(line.of_which_refunds ?? "0.00")]);
    const isUnpriced = line.held_value === null && line.copies_held + line.packs_left > 0;
    const parts = isWhole ? [line.cost, isUnpriced && isZero(sold) ? null : sum([sold, line.held_value ?? "0.00"]), line.result] : [line.money_out, line.money_in, line.realized];
    const marks = [line.provisional && isWhole && line.result !== null && "so far", line.estimated && "estimated"].filter(Boolean).join(", ");
    return parts.map((value, at) => (
      <td key={at} className={`num ${at === 2 ? (lookOf(value) ?? "") : ""}`}>
        {value === null ? <span className="money-unknown">{at === 2 && !isWhole ? "" : "not known"}</span> : at === 2 ? signed(value) : amount(value)}
        {at === 2 && marks && <small>{marks}</small>}
        {at === 1 && isWhole && isUnpriced && value !== null && <small>no price today</small>}
        {at === 1 && isWhole && line.held_value_unknown_cost !== null && !isZero(line.held_value_unknown_cost) && <small>{amount(line.held_value_unknown_cost)} of it without a cost</small>}
      </td>
    ));
  };
  const totals = data?.totals;
  const inside = areas.totals.of_which_shipping_fees;
  return (
    <section className="money-form" aria-labelledby="money-where">
      <div className="money-line-head">
        <h2 id="money-where">Where the money went</h2>
        <MenuButton small label={`Group: ${BY[by]}`} entries={GROUPS.map((one) => ({ label: BY[one], checked: one === by, onSelect: () => choose(one) }))}>{BY[by]}</MenuButton>
      </div>
      {by !== "area" && by !== "month" && <SearchInput label="Search in this list" value={typed} onChange={(text) => { setLimit(25); setTyped(text); }} />}
      {!data ? (grouped.error ? <Note kind="bad" action={<Button small onClick={() => void grouped.refetch()}>Try again</Button>}>This list could not be loaded. {messageOf(grouped.error)}</Note> : <Loading lines={5} label="Loading the list" />) : rows.length === 0 ? <p className="small">{q ? "Nothing matches." : "Nothing in this time."}</p> : (
        <table className="money-table" aria-labelledby="money-where">
          <thead><tr>{(isWhole ? ["Paid for", "Paid", "Now or sold", "Result"] : ["Paid for", "Paid", "Received", "Profit from sales"]).map((heading, at) => <th key={heading} scope="col" className={at > 0 ? "num" : undefined}>{by === "month" && at === 0 ? "Month" : heading}</th>)}</tr></thead>
          <tbody>{rows.map((line) => <tr key={line.key}><th scope="row">{line.item?.kind === "card" ? <Link to={`/cards/${line.item.key.split("/")[0]}`}>{labelOf(by, line)}</Link> : labelOf(by, line)}{line.item?.kind === "card" && <small>{lineWords({ item: line.item, label: line.label }).code}</small>}</th>{cells(line)}</tr>)}</tbody>
          {totals && <tfoot><tr><th scope="row">Total</th>{cells(totals)}</tr></tfoot>}
        </table>
      )}
      {data && data.total > data.lines.length && <div className="money-flush"><Button look="quiet" small busy={grouped.isFetching} onClick={() => setLimit(limit + 50)}>Show {number(Math.min(50, data.total - data.lines.length))} more</Button></div>}
      {inside !== null && !isZero(inside) && <p className="small">Postage and fees of {amount(inside)} are inside these costs, shared by the value of each item. Selling fees and postage are taken off the sales.</p>}
    </section>
  );
}

const OPENINGS = 5;

function Openings({ filter: { from, to } }: { filter: ResultFilter }) {
  const { data, error, refetch } = useQuery(openingsQuery);
  const [all, setAll] = useState(false);
  const shown = useMemo(() => (data ?? []).filter(({ opened_on: day }) => (!from || day >= from) && (!to || day <= to)).toSorted((a, b) => (a.opened_on < b.opened_on ? 1 : -1)), [data, from, to]);
  if (error && !data) return <Note kind="bad" action={<Button small onClick={() => void refetch()}>Try again</Button>}>The openings could not be loaded. {messageOf(error)}</Note>;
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
