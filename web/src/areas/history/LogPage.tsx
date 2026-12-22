import "./history.css";
import "../../ui/Table.css";

import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router";

import { messageOf } from "../../api/errors";
import { historyStatusQuery } from "../../data/history";
import { useOpenLibrary } from "../../data/openLibrary";
import { Button } from "../../ui/Button";
import { Chips, FilterChip } from "../../ui/Chip";
import { Dialog } from "../../ui/Dialog";
import { DateField, SearchInput, Select, TextField } from "../../ui/Field";
import { Icon } from "../../ui/Icon";
import { Link } from "../../ui/Link";
import { LoadingRows } from "../../ui/Loading";
import { Note } from "../../ui/Note";
import { Empty, Page } from "../../ui/Page";
import { Pager } from "../../ui/Pager";
import { fieldsReady } from "../../ui/useField";
import { useMedia } from "../../ui/useMedia";
import { useDay } from "../../ui/useReadField";
import { type Change, changesOf, type FieldChange, itemWords } from "./changes";
import { LOG_FILTERS, LOG_PARAMS, type LogFilter, logCountQuery, logQuery, type LogQuestion, PAGE } from "./data";
import { ACTIONS, actionWord, asLines, changeWords, entryWords, type LogEntry, sizeWords, SOURCES, sourceWord, THING_NAMES, thingWord, whereOf, whoOf } from "./words";

const NAMES: Record<LogFilter, string> = {
  entity_type: "What changed", entity_id: "Which one", actor: "Who", source: "Source", action: "Action", since: "From", until: "Until",
};
const CHOICES: Partial<Record<LogFilter, Readonly<Record<string, string>>>> = { source: SOURCES, action: ACTIONS, entity_type: THING_NAMES };
const WAIT_MS = 300;
const day = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", year: "numeric" });
const time = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", second: "2-digit" });

/** Every line of the log, with who, when, before and after. */
export function Component() {
  const [params, setParams] = useSearchParams();
  const question = useMemo(() => Object.fromEntries(LOG_PARAMS.flatMap((name) => (params.get(name) ? [[name, params.get(name)!]] : []))) as LogQuestion, [params]);
  const page = Math.max(1, Number.parseInt(params.get("page") ?? "1", 10) || 1);
  const log = useQuery(logQuery(question, page));
  const known = log.data?.total ?? undefined;
  const count = useQuery({ ...logCountQuery(question), enabled: log.data !== undefined && known === undefined });
  const { data: status } = useQuery(historyStatusQuery);
  const [typed, setTyped] = useState<string>(); // until it is searched for
  const [choosing, setChoosing] = useState<readonly LogFilter[]>();
  const [open, setOpen] = useState<string>();
  const wide = useMedia("(min-width: 1000px)");

  const waiting = useRef<ReturnType<typeof setTimeout>>(undefined);
  const ask = (next: LogQuestion, to = 1, replace = false) => {
    clearTimeout(waiting.current);
    setTyped(undefined);
    const address = new URLSearchParams(Object.entries(next).filter(([, value]) => value));
    if (to > 1) address.set("page", `${to}`);
    setParams(address, { replace, preventScrollReset: to === page });
  };
  const search = (text: string) => {
    setTyped(text);
    clearTimeout(waiting.current);
    waiting.current = setTimeout(() => ask({ ...question, q: text.trim() }, 1, true), WAIT_MS);
  };
  useEffect(() => () => clearTimeout(waiting.current), []);

  const total = known ?? count.data ?? undefined;
  const items = log.data?.items ?? [];
  const first = (page - 1) * PAGE + 1;
  const filtered = LOG_PARAMS.some((name) => question[name]);
  const clear = () => ask({});
  const related = (id: string) => ask({ correlation_id: id });
  const bytes = Number(status?.storage.total_bytes ?? 0);
  return (
    <Page title="Full log" intro="Every change with who, when, before and after. Entries are never edited; an undo is a new entry.">
      <div className="history-bar">
        <SearchInput label="Search all entries" value={typed ?? question.q ?? ""} onChange={search} />
        <Button onClick={() => setChoosing(LOG_FILTERS)}><Icon name="filter" />Filters</Button>
        <p className="small" role="status">
          {items.length > 0 && `${first.toLocaleString("en-US")} to ${(first + items.length - 1).toLocaleString("en-US")} of ${total?.toLocaleString("en-US") ?? "more"}`}
          {items.length > 0 && bytes > 0 && ", "}
          {bytes > 0 && `log size ${sizeWords(bytes)}`}
        </p>
      </div>
      <div className="history-filters">
        <Chips label="Filters">
          {question.correlation_id && <FilterChip label="Together" value="One action" onOpen={() => ask({ ...question, correlation_id: "" })} onClear={() => ask({ ...question, correlation_id: "" })} />}
          {LOG_FILTERS.map((name) => (
            <FilterChip key={name} label={NAMES[name]} value={question[name] && shownValue(name, question[name])} onOpen={() => setChoosing([name])} onClear={() => ask({ ...question, [name]: "" })} />
          ))}
          {LOG_PARAMS.filter((name) => question[name]).length > 1 && <Button look="quiet" small onClick={clear}>Clear filters</Button>}
        </Chips>
      </div>
      {log.error && log.data && <Note kind="warn" action={<Button small onClick={() => void log.refetch()}>Try again</Button>}>{messageOf(log.error)}</Note>}
      {!log.data
        ? log.error
          ? <Empty icon="warning" title="The log could not be loaded" action={<div className="chips"><Button look="main" onClick={() => void log.refetch()}>Try again</Button>{filtered && <Button onClick={clear}>Clear filters</Button>}</div>}>{messageOf(log.error)}</Empty>
          : <LoadingRows label="Loading the log" />
        : items.length === 0
          ? <Empty icon="search" title={filtered ? "No entry matches" : "Nothing was written yet"} action={filtered ? <Button look="main" onClick={clear}>Clear filters</Button> : page > 1 && <Button look="main" onClick={() => ask(question)}>First page</Button>} />
          : (
            <div className={log.isPlaceholderData ? "history-days--old" : undefined}>
              {wide
                ? <LogTable items={items} open={open} onOpen={setOpen} onRelated={related} />
                : <LogList items={items} open={open} onOpen={setOpen} onRelated={related} />}
            </div>
          )}
      <div className="history-pages">
        <span className="small">{PAGE} per page</span>
        <Pager label="Pages" page={page} pages={total === undefined ? page + (log.data?.has_more ? 1 : 0) : Math.ceil(total / PAGE)} onChange={(next) => ask(question, next)} />
      </div>
      <Dialog open={choosing !== undefined} onClose={() => setChoosing(undefined)} title={choosing?.length === 1 ? NAMES[choosing[0]!] : "Filters"}>
        {choosing && <FilterForm names={choosing} question={question} onDone={(next) => {
          setChoosing(undefined);
          ask(next);
        }} />}
      </Dialog>
    </Page>
  );
}

function shownValue(name: LogFilter, value: string): string {
  if (name === "source") return sourceWord(value);
  if (name === "action") return actionWord(value);
  if (name === "entity_type") return thingWord(value);
  if (name === "entity_id") return itemWords(value);
  if (name !== "since" && name !== "until") return value;
  const date = new Date(value.length === 10 ? `${value}T00:00` : value);
  return `${NAMES[name]} ${Number.isNaN(date.getTime()) ? value : day.format(date)}`;
}

function FilterForm({ names, question, onDone }: { names: readonly LogFilter[]; question: LogQuestion; onDone: (question: LogQuestion) => void }) {
  const [draft, setDraft] = useState<LogQuestion>({ ...question, entity_id: question.entity_id?.replace(/\.(json|ydk)$/i, "") ?? "" });
  const from = useDay({ start: question.since?.slice(0, 10) ?? "", optional: true });
  const until = useDay({ start: question.until?.slice(0, 10) ?? "", optional: true, check: (last) => (from.value !== null && last < from.value ? "This is before the first day." : undefined) });
  const days = { since: from, until };
  const field = (name: LogFilter) => {
    if (name === "since" || name === "until") return <DateField key={name} label={NAMES[name]} {...days[name].props} />;
    const value = draft[name] ?? "";
    const common = { label: NAMES[name], value, onChange: (event: { currentTarget: { value: string } }) => setDraft({ ...draft, [name]: event.currentTarget.value }) };
    const choices = CHOICES[name];
    if (!choices) return <TextField key={name} {...common} autoComplete="off" hint={name === "entity_id" ? "A collection, a deck, or a deck folder. A deck in a folder: Folder/Deck." : undefined} />;
    return (
      <Select key={name} {...common}>
        <option value="">Any</option>
        {[...new Set([...Object.keys(choices), ...(value ? [value] : [])])]
          .map((one) => ({ one, words: shownValue(name, one) }))
          .toSorted((a, b) => a.words.localeCompare(b.words))
          .map(({ one, words }) => <option key={one} value={one}>{words}</option>)}
      </Select>
    );
  };
  return (
    <form
      noValidate
      onSubmit={(event) => {
        event.preventDefault();
        const shown = names.flatMap((name) => (name === "since" || name === "until" ? [days[name]] : []));
        if (!fieldsReady(event.currentTarget, shown)) return;
        const chosen = { ...draft, ...Object.fromEntries(names.flatMap((name) => (name === "since" || name === "until" ? [[name, days[name].value === question[name]?.slice(0, 10) ? question[name] : (days[name].value ?? "")]] : []))) };
        onDone(Object.fromEntries(Object.entries(chosen).map(([name, value]) => [name, value.trim()])));
      }}
    >
      {names.map(field)}
      <div className="actions">
        <Button look="quiet" onClick={() => onDone({ ...question, ...Object.fromEntries(names.map((name) => [name, ""])) })}>Clear</Button>
        <Button look="main" type="submit">Show</Button>
      </div>
    </form>
  );
}

interface LogProps {
  items: LogEntry[];
  open: string | undefined;
  onOpen: (id: string | undefined) => void;
  onRelated: (id: string) => void;
}

/** The day stands once, above its entries. */
const startsDay = (items: LogEntry[], at: number) => at === 0 || day.format(new Date(items[at]!.timestamp)) !== day.format(new Date(items[at - 1]!.timestamp));

function LogTable({ items, open, onOpen, onRelated }: LogProps) {
  return (
    <table className="table history-log" aria-label="Entries">
      <thead><tr>{["Time (local)", "Source", "Action", "Where", "Entry", "Change", "Who"].map((name) => <th key={name} scope="col">{name}</th>)}</tr></thead>
      {items.map((entry, at) => {
        const isOpen = open === entry.id;
        const date = new Date(entry.timestamp);
        return (
          <tbody key={entry.id}>
            {startsDay(items, at) && <tr className="history-log-day"><th scope="colgroup" colSpan={7}>{day.format(date)}</th></tr>}
            <tr onClick={() => onOpen(isOpen ? undefined : entry.id)}>
              <td>{time.format(date)}</td>
              <td>{sourceWord(entry.source)}</td>
              <td>{actionWord(entry.action)}</td>
              <td>{whereOf(entry)}</td>
              <td><button type="button" aria-expanded={isOpen} onClick={(event) => {
                event.stopPropagation();
                onOpen(isOpen ? undefined : entry.id);
              }}>{entryWords(entry)}</button></td>
              <td>{changeWords(entry)}</td>
              <td>{whoOf(entry)}</td>
            </tr>
            {isOpen && <tr className="history-log-open"><td colSpan={7}><EntryDetails entry={entry} onRelated={onRelated} /></td></tr>}
          </tbody>
        );
      })}
    </table>
  );
}

function LogList({ items, open, onOpen, onRelated }: LogProps) {
  return (
    <ul className="history-log" aria-label="Entries">
      {items.map((entry, at) => {
        const isOpen = open === entry.id;
        const date = new Date(entry.timestamp);
        return (
          <li key={entry.id}>
            {startsDay(items, at) && <h2>{day.format(date)}</h2>}
            <button type="button" aria-expanded={isOpen} onClick={() => onOpen(isOpen ? undefined : entry.id)}>
              <span>
                <b>{entryWords(entry)}</b>
                <small>{[time.format(date), sourceWord(entry.source), actionWord(entry.action), whoOf(entry)].filter(Boolean).join(", ")}</small>
                <small>{whereOf(entry)} {changeWords(entry)}</small>
              </span>
              <Icon name={isOpen ? "up" : "down"} />
            </button>
            {isOpen && <EntryDetails entry={entry} onRelated={onRelated} />}
          </li>
        );
      })}
    </ul>
  );
}

const LINES = 40;
function Lines({ value }: { value: unknown }) {
  const [all, setAll] = useState(false);
  const lines = asLines(value).split("\n");
  return (
    <>
      <pre>{(all ? lines : lines.slice(0, LINES)).join("\n")}</pre>
      {!all && lines.length > LINES && <Button small look="quiet" onClick={() => setAll(true)}>{lines.length - LINES} more lines</Button>}
    </>
  );
}

const FIRST = 20;

/** First only what is different, old and new; everything else on demand, and the raw form behind "More details". */
function EntryDetails({ entry, onRelated }: { entry: LogEntry; onRelated: (id: string) => void }) {
  const { library } = useOpenLibrary();
  const [all, setAll] = useState(false);
  const [long, setLong] = useState(false);
  const changes = changesOf(entry, (passcode) => {
    const at = library?.cardOf.get(passcode);
    return at === undefined ? `Card ${passcode}` : library!.cards.name[at]!;
  });
  const shown = changes.map((change) => ({ ...change, fields: change.fields.filter((field) => all || !field.same) })).filter(({ fields }) => fields.length > 0);
  const hasSame = changes.some(({ fields }) => fields.some((field) => field.same));
  const { blob, ...metadata } = entry.metadata ?? {};
  const facts: [string, string | null | undefined][] = [
    ["Entry", entry.id], ["Group", entry.correlation_id], ["Came through", sourceWord(entry.via)], ["Item", [entry.entity_type, entry.entity_id].filter(Boolean).join(" ")],
    ["Operation", entry.operation], ["Reason", entry.reason], ["UTC", entry.timestamp.replace("T", " ").replace("Z", "")],
  ];
  return (
    <div className="history-details">
      {shown.length === 0 && <p className="small">{hasSame ? "Nothing is different before and after." : "No fields were written for this entry."}</p>}
      {(long ? shown : shown.slice(0, FIRST)).map((change, at) => <ChangeList key={at} change={change} />)}
      {!long && shown.length > FIRST && <Button small look="quiet" onClick={() => setLong(true)}>{shown.length - FIRST} more</Button>}
      <div className="chips">
        {hasSame && <Button small aria-pressed={all} onClick={() => setAll(!all)}>{all ? "Only what changed" : "Show all fields"}</Button>}
        {entry.correlation_id && <Button small onClick={() => onRelated(entry.correlation_id!)}>Everything done together</Button>}
      </div>
      <details>
        <summary>More details</summary>
        <dl className="history-facts">{facts.map(([name, value]) => value && <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</dl>
        <div className="history-raw">
          <div><h2>Before</h2><Lines value={entry.before} /></div>
          <div><h2>After</h2><Lines value={entry.after} /></div>
          {Object.keys(metadata).length > 0 && <div><h2>Notes of the program</h2><Lines value={metadata} /></div>}
        </div>
        {blob ? <Link to={`/api/v1/history/${encodeURIComponent(entry.id)}/full`} target="_blank" rel="noreferrer">Full change (JSON)</Link> : null}
      </details>
    </div>
  );
}

function ChangeList({ change: { title, fields } }: { change: Change }) {
  return (
    <div>
      {title && <h2>{title}</h2>}
      <dl className="history-changes">{fields.map((field) => <div key={field.name} className={field.same ? "history-same" : undefined}><dt>{field.name}</dt><dd><Value field={field} /></dd></div>)}</dl>
    </div>
  );
}

function Value({ field: { old, now, same } }: { field: FieldChange }) {
  if (same) return now ?? old;
  return (
    <>
      {old !== undefined && <><span className="sr">was </span><del>{old}</del></>}
      {old !== undefined && now !== undefined && <span aria-hidden="true"> → </span>}
      {now !== undefined ? <><span className="sr">{old === undefined ? "new: " : ", now "}</span><ins>{now}</ins></> : <span> removed</span>}
    </>
  );
}
