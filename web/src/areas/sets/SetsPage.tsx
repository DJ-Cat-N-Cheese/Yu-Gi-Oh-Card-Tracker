import "./sets.css";

import { memo, useDeferredValue, useMemo, useState } from "react";
import { useSearchParams } from "react-router";

import { messageOf } from "../../api/errors";
import { setAddress } from "../../data/addresses";
import type { CardSet } from "../../data/library";
import { longDate, today } from "../../data/money";
import { useOwnedLibrary } from "../../data/openLibrary";
import { usePreferences, useRememberChoice } from "../../data/preferences";
import { dayOfSet, type SetProgress, setProgress } from "../../data/query/sets";
import { Button, ButtonLink } from "../../ui/Button";
import { Chip, Chips, FilterChip } from "../../ui/Chip";
import { SearchInput } from "../../ui/Field";
import { counted } from "../../ui/Figures";
import { Icon } from "../../ui/Icon";
import { Link } from "../../ui/Link";
import { Bone, LoadingWall } from "../../ui/Loading";
import { loadLater } from "../../ui/loadLater";
import { MenuButton } from "../../ui/Menu";
import { Note } from "../../ui/Note";
import { Empty, Page } from "../../ui/Page";
import { reloadPage } from "../../ui/reloadPage";
import { useAddressText } from "../../ui/useAddressText";
import { Cover } from "./Cover";
import type { Limits } from "./LimitsDialog";
import { isIn, isSoon, listSets, type Rarest, rarestOf, readSort, type SetFilter, type Sort, sortBy, type SortKey, SORTS, sortText, type State, STATES } from "./list";
import { Owned } from "./Owned";

const windows = loadLater(() => import("./windows"));
const DAY = /^\d{4}-\d{2}-\d{2}$/;
const dayIn = (text: string | null) => (text && DAY.test(text) ? text : null);
const numberIn = (text: string | undefined) => (text && /^\d+$/.test(text) ? Number(text) : null);
const sets = (number: number) => `${number.toLocaleString("en-US")} ${number === 1 ? "set" : "sets"}`;

/** `from 1 March 2020`, `10 to 40` */
function words<Value>(from: Value | null, to: Value | null, text: (value: Value) => string): string | undefined {
  if (from === null) return to === null ? undefined : `up to ${text(to)}`;
  return to === null ? `from ${text(from)}` : `${text(from)} to ${text(to)}`;
}

/** Every set with its cover and how much of it is owned. */
export function Component() {
  const { library, error, retry, open, isOld } = useOwnedLibrary();
  const [params, setParams] = useSearchParams();
  const [typed, search] = useAddressText();
  const text = useDeferredValue(typed);
  const [filtering, setFiltering] = useState(false);
  const choices = usePreferences()?.sets;
  const remember = useRememberChoice();
  const { module: more, failed } = windows.useWindows(filtering);
  const progress = useMemo(() => library && setProgress(library), [library]);
  const now = today();
  // Without a collection nobody can own anything, and nothing says so.
  const counts = open.from === "all" || (open.from === "open" && open.file !== null);
  const asked = params.get("show") ?? "";
  const state: State = Object.hasOwn(STATES, asked) && (counts || asked === "soon") ? (asked as State) : "all";
  const [least, most] = (params.get("cards") ?? "").split("..");
  const limits: Limits = { from: dayIn(params.get("from")), to: dayIn(params.get("to")), least: numberIn(least), most: numberIn(most) };
  const { from, to } = limits;
  const sort = readSort(params.get("sort") ?? choices?.sort, counts);
  const { key, descending } = sort;
  const shown = useMemo(
    () => library && progress && listSets(library, progress, { text, state, from, to, least: limits.least, most: limits.most }, { key, descending }, now),
    [library, progress, text, state, from, to, limits.least, limits.most, key, descending, now],
  );

  if (error) {
    return (
      <Page title="Sets">
        <Empty icon="warning" title="The sets could not be loaded" action={<Button look="main" onClick={retry}>Try again</Button>}>Nothing is lost. {messageOf(error)}</Empty>
      </Page>
    );
  }
  if (!library || !progress || !shown) return <Page title="Sets"><Bone className="sets-bar-bone" /><LoadingWall label="Loading the sets" count={12} /></Page>;

  const put = (values: Record<string, string | undefined>) => setParams((before) => {
    const next = new URLSearchParams(before);
    for (const [name, value] of Object.entries(values)) {
      if (value) next.set(name, value);
      else next.delete(name);
    }
    return next;
  }, { replace: true, preventScrollReset: true });
  const setLimits = (next: Limits) => put({
    from: next.from ?? undefined, to: next.to ?? undefined, cards: next.least === null && next.most === null ? undefined : `${next.least ?? ""}..${next.most ?? ""}`,
  });
  const setSort = (next: Sort) => {
    put({ sort: sortText(next) });
    remember({ sets: { sort: sortText(next) } });
  };
  const clear = () => {
    search("");
    put({ q: undefined, show: undefined, from: undefined, to: undefined, cards: undefined });
  };
  const days = library.sets.map(dayOfSet);
  const soon = library.sets.map((_, set) => set).filter((set) => isSoon(days[set]!, now)).toSorted((a, b) => days[a]!.localeCompare(days[b]!));
  const filter: SetFilter = { text, state, ...limits };
  const isPlain = text.trim() === "" && state === "all" && Object.values(limits).every((limit) => limit === null);
  // What comes out next stands above the list and not a second time in it.
  const next = isPlain ? soon[0] : undefined;
  const rows = next === undefined ? shown : shown.filter((set) => !isSoon(days[set]!, now));
  const numberOf: Record<State, number> = {
    all: library.sets.length,
    started: progress.filter((one) => isIn(one, "started")).length,
    complete: progress.filter((one) => isIn(one, "complete")).length,
    soon: soon.length,
  };
  const states = (Object.keys(STATES) as State[]).filter((one) => one === "all" || one === state || (one === "soon" ? soon.length > 0 : counts));
  const small = choices?.size === "small";
  const rarest = rarestOf(library);
  return (
    <Page title="Sets" isOld={isOld} actions={<ButtonLink look="quiet" to="/catalog?add=set"><Icon name="download" />Import from a link</ButtonLink>} intro={<span role="status">{isPlain ? sets(library.sets.length) : `${rows.length.toLocaleString("en-US")} of ${sets(library.sets.length)}`}</span>}>
      <div className="sets-bar">
        <SearchInput label="Search sets or codes" value={typed} onChange={search} />
        <Chips label="Filters">
          {states.map((one) => (
            <Chip key={one} on={one === state} onChange={() => put({ show: one === "all" || one === state ? undefined : one })}>{one === "all" ? STATES.all : `${STATES[one]} ${numberOf[one].toLocaleString("en-US")}`}</Chip>
          ))}
          <FilterChip label="Release date" value={words(from, to, longDate)} onOpen={() => setFiltering(true)} onClear={() => setLimits({ ...limits, from: null, to: null })} />
          <FilterChip label="Number of cards" value={words(limits.least, limits.most, (one) => one.toLocaleString("en-US"))?.concat(" cards")} onOpen={() => setFiltering(true)} onClear={() => setLimits({ ...limits, least: null, most: null })} />
        </Chips>
        <MenuButton
          label={`Sort: ${SORTS[key]}`}
          entries={[
            ...(Object.keys(SORTS) as SortKey[]).filter((one) => counts || one !== "complete").map((one) => ({ label: SORTS[one], checked: one === key, onSelect: () => setSort(sortBy(one)) })),
            "line",
            { label: "Reversed", checked: descending !== sortBy(key).descending, onSelect: () => setSort({ key, descending: !descending }) },
          ]}
        >
          <Icon name="sort" /><span className="sets-sort">{SORTS[key]}</span>
        </MenuButton>
        <MenuButton
          label="What is shown"
          icon="eye"
          entries={[
            { label: "Large covers", icon: "sets", checked: !small, onSelect: () => remember({ sets: { size: "large" } }) },
            { label: "Small covers", icon: "tiles", checked: small, onSelect: () => remember({ sets: { size: "small" } }) },
          ]}
        />
      </div>
      {next !== undefined && (
        <section className="sets-soon" aria-label="Coming soon">
          <Cover set={library.sets[next]!} rarest={rarest} soon first />
          <div>
            <small>Coming soon</small>
            <h2><Link to={setAddress(library.sets[next]!.id)}>{library.sets[next]!.name}</Link></h2>
            <p>Comes out on {longDate(days[next]!)}. {progress[next]!.cards === 0 ? "No card is known yet." : `${counted(progress[next]!.cards, "card")} ${progress[next]!.cards === 1 ? "is" : "are"} known so far.`}</p>
          </div>
          {soon.length > 1 && <Button look="quiet" onClick={() => put({ show: "soon" })}>{(soon.length - 1).toLocaleString("en-US")} more coming</Button>}
        </section>
      )}
      {rows.length > 0 && (
        <ul className={small ? "sets-tiles sets-tiles--small" : "sets-tiles"} aria-label="Sets">
          {rows.map((set, row) => <SetTile key={library.sets[set]!.id} set={library.sets[set]!} rarest={rarest} progress={progress[set]!} counts={counts} soon={isSoon(days[set]!, now)} first={row < 8} />)}
        </ul>
      )}
      {rows.length === 0 && next === undefined && (
        library.sets.length === 0
          ? <Empty icon="sets" title="No sets yet">They arrive with the card catalog.</Empty>
          : <Empty icon="search" title={filter.text.trim() ? "No set matches the search" : "No set matches"} action={<Button look="main" onClick={clear}>Show all sets</Button>} />
      )}
      {failed && filtering && <Note kind="bad" action={<Button small onClick={reloadPage}>Reload the page</Button>}>This window could not be loaded.</Note>}
      {more && <more.LimitsDialog open={filtering} limits={limits} largest={Math.max(...progress.map((one) => one.cards))} onChoose={setLimits} onClose={() => setFiltering(false)} />}
    </Page>
  );
}

const SetTile = memo(function SetTile({ set, rarest, progress: { cards, owned, printings }, counts, soon, first }: { set: CardSet; rarest: Rarest; progress: SetProgress; counts: boolean; soon: boolean; first: boolean }) {
  const day = dayOfSet(set);
  return (
    <li className="sets-tile">
      <Link to={setAddress(set.id)}>
        <Cover set={set} rarest={rarest} first={first} />
        <b>{set.name}</b>
        <span className="sets-line">
          <span>{set.code}</span>
          <span><Icon name="cards" /><span aria-hidden="true">{cards.toLocaleString("en-US")}</span><span className="sr">{counted(cards, "card")}</span></span>
        </span>
        <span>{day ? `${soon ? "Comes out " : ""}${longDate(day)}` : "Day not known"}</span>
        {counts && printings > 0 && <Owned owned={owned} total={printings} unit="printings" />}
      </Link>
    </li>
  );
});
