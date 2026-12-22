import "./scan.css";

import { useQuery } from "@tanstack/react-query";
import { useDeferredValue, useMemo, useState } from "react";
import { useSearchParams } from "react-router";

import { messageOf } from "../../api/errors";
import { textsQuery } from "../../data/catalog";
import { FILTER_LABELS } from "../../data/query/filter";
import { cardsOf, type Item, itemsQuery, type ScanSession, sessionQuery, useScanNews } from "../../data/scan";
import { Button, ButtonLink } from "../../ui/Button";
import { Chip, Chips, FilterChip } from "../../ui/Chip";
import { Dialog } from "../../ui/Dialog";
import { SearchInput, Select } from "../../ui/Field";
import { Figures } from "../../ui/Figures";
import { Icon } from "../../ui/Icon";
import { Bone, LoadingRows } from "../../ui/Loading";
import { MenuButton, type MenuEntry } from "../../ui/Menu";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Empty, Page } from "../../ui/Page";
import { Price } from "../../ui/Price";
import { Row } from "../../ui/Row";
import { SelectionBar } from "../../ui/SelectionBar";
import { VirtualList } from "../../ui/Virtual";
import { priceOf, seen, useClear, useSave, useItemsChange, useOneMore, useTakeOut } from "./data";
import { exportSession } from "./export";
import { FromDialog } from "./FromDialog";
import { ChangeDialog } from "./ItemDialog";
import { ItemDoubt, ItemMarks, ItemPrinting, ItemProduct, ItemThumb, itemWords } from "./ItemRow";
import { canSayFrom, doubtOf, type Facet, type FacetOption, FACETS, type Group, isUncertain, type ListQuestion, listed, type Order, orderIn, ORDERS, optionsOf, rememberOrder, valueOf } from "./list";
import { SaveCards } from "./SaveCards";
import { type Target, useTarget } from "./useTarget";

/** Always there; every other filter gets a chip once it is set. */
const CHIPS: readonly Facet[] = ["rarities", "sets"];

export function Component() {
  useScanNews();
  const session = useQuery(sessionQuery);
  const items = useQuery(itemsQuery);
  const target = useTarget();
  const save = useSave();
  const back = <ButtonLink to="/scan"><Icon name="camera" />Scan more</ButtonLink>;
  if (session.data && items.data) return items.data.length > 0 ? <All save={save} session={session.data} items={items.data} target={target} /> : (
    <Page title="Scanned cards"><NotSavedNote change={save} /><Empty icon="camera" title="No scanned cards" action={back}>Cards you scan wait here until you save them.</Empty></Page>
  );
  const error = session.error ?? items.error;
  return (
    <Page title="Scanned cards">
      {error ? (
        <Empty icon="warning" title="The scan session could not be loaded" action={<Button look="main" onClick={() => void Promise.all([session.refetch(), items.refetch()])}>Try again</Button>}>Nothing is lost. {messageOf(error)}</Empty>
      ) : <LoadingRows label="Loading the scanned cards" />}
    </Page>
  );
}

function useListQuestion() {
  const [params, setParams] = useSearchParams();
  const [text, setText] = useState(params.get("q") ?? "");
  const wanted = useDeferredValue(text);
  const question = useMemo<ListQuestion>(() => {
    return {
      text: wanted,
      order: orderIn(params.get("sort")),
      uncertain: params.has("uncertain"),
      facets: Object.fromEntries(FACETS.flatMap((name) => (params.get(name) ? [[name, params.get(name)!]] : []))),
    };
  }, [params, wanted]);
  const put = (changes: Record<string, string | undefined>) =>
    setParams((before) => {
      const next = new URLSearchParams(before);
      for (const [name, value] of Object.entries(changes)) {
        if (value) next.set(name, value);
        else next.delete(name);
      }
      return next;
    }, { replace: true, preventScrollReset: true });
  return {
    question, text, put,
    search: (next: string) => {
      setText(next);
      put({ q: next.trim() || undefined });
    },
    clear: () => {
      setText("");
      put(Object.fromEntries([...FACETS, "q", "uncertain"].map((name) => [name, undefined])));
    },
  };
}

function All({ save, session, items, target }: { save: ReturnType<typeof useSave>; session: ScanSession; items: Item[]; target: Target }) {
  const { library } = target;
  const { question, text, search, put, clear: clearFilters } = useListQuestion();
  const [filtering, setFiltering] = useState(false);
  const [changing, setChanging] = useState<readonly Item[]>();
  const [asking, setAsking] = useState<readonly Item[]>();
  const takeOut = useTakeOut();
  const [ticked, setTicked] = useState<ReadonlySet<string>>(new Set());
  // Only once somebody searches: they are the largest part of the catalog.
  const { data: texts } = useQuery({ ...textsQuery(library?.version ?? ""), enabled: library !== undefined && question.text.trim() !== "" });
  const groups = useMemo(() => listed(items, question, library, texts?.text), [items, library, question, texts]);
  const options = useMemo(() => optionsOf(items, library), [items, library]);
  const ready = useMemo(() => items.filter(({ state }) => state === "ready"), [items]);
  const value = useMemo(() => valueOf(ready, (item) => priceOf(library, item)), [ready, library]);
  const clear = useClear();
  const change = useItemsChange(() => setTicked(new Set()));
  const copy = useOneMore();
  const byId = useMemo(() => new Map(items.map((item) => [item.id, item])), [items]);
  const chosen = [...ticked].flatMap((id) => byId.get(id) ?? []);
  const shown = groups.reduce((sum, group) => sum + group.items.length, 0);
  const uncertain = items.filter(isUncertain).length;
  const isFiltered = question.text.trim() !== "" || question.uncertain || Object.keys(question.facets).length > 0;
  const saved = items.filter(({ filed }) => filed).length;
  const remove = (gone: readonly Item[]) => (gone[0]?.filed ? takeOut.run(gone[0]) : change.run({ action: "remove", items: seen(gone) }));
  const tick = (group: Group, on: boolean) => {
    const next = new Set(ticked);
    for (const { id } of group.items) {
      if (on) next.add(id);
      else next.delete(id);
    }
    setTicked(next);
  };
  const entriesOf = ({ items: [first, ...rest] }: Group): MenuEntry[] => {
    const all = [first!, ...rest];
    const many = rest.length > 0;
    return [
      ...(many ? [{ label: `Change all ${all.length}`, icon: "edit" as const, onSelect: () => setChanging(all) }] : []),
      { label: many ? "Look at one of them" : "Look and change", icon: "edit", onSelect: () => setChanging([first!]) },
      ...(first!.state === "needs_review" ? [{ label: "Answer in Review", icon: "check" as const, to: `/review?card=${first!.id}` }] : []),
      ...(first!.state === "ready" ? [{ label: "One more copy", icon: "copies" as const, onSelect: () => copy.run(first!) }] : []),
      ...(canSayFrom(first!) ? [{ label: "From which product", icon: "sealed" as const, onSelect: () => setAsking(all) }] : []),
      "line",
      { label: many ? "Remove one of them" : "Remove", icon: "trash", danger: true, onSelect: () => remove([first!]) },
      ...(many ? [{ label: `Remove all ${all.length}`, icon: "trash" as const, danger: true, onSelect: () => remove(all) }] : []),
    ];
  };

  return (
    <Page
      title="Scanned cards"
      intro={saved === 0 ? "Not in your collection yet." : `${cardsOf(saved)} of opened products ${saved === 1 ? "is" : "are"} in your collection already.`}
      actions={
        <div className="scan-all-top">
          {ready.length > 0 && (value ? <Figures totals={{ copies: ready.length, value }} /> : <Bone className="scan-figures-bone" />)}
          <ButtonLink to="/scan"><Icon name="camera" />Scan more</ButtonLink>
          <MenuButton
            label="Session" entries={[
              { label: "Export", hint: "A file with all cards", icon: "download", onSelect: () => void exportSession() },
              { label: "Clear", hint: saved > 0 ? "Saved cards stay in the collection" : "Open questions stay in Review", icon: "trash", danger: true, disabled: ready.length + saved === 0, onSelect: () => clear.run({ count: ready.length + saved }) },
            ]}
          />
        </div>
      }
    >
      <div className="scan-bar">
        <SearchInput label="Search" value={text} onChange={search} />
        <Chips label="Filters">
          {uncertain > 0 && <Chip on={question.uncertain} icon="warning" onChange={(on) => put({ uncertain: on ? "1" : undefined })}>{`Uncertain ${uncertain}`}</Chip>}
          {FACETS.filter((name) => CHIPS.includes(name) || question.facets[name]).map((name) => (
            <FilterChip
              key={name} label={FILTER_LABELS[name]} value={question.facets[name] && (options[name].find(({ value: one }) => one === question.facets[name])?.label ?? question.facets[name])}
              onOpen={() => setFiltering(true)} onClear={() => put({ [name]: undefined })}
            />
          ))}
          <Button look="quiet" small aria-haspopup="dialog" onClick={() => setFiltering(true)}><Icon name="filter" />All filters</Button>
        </Chips>
        <MenuButton label={`Sort: ${ORDERS[question.order]}`} entries={(Object.keys(ORDERS) as Order[]).map((name) => ({ label: ORDERS[name], checked: name === question.order, onSelect: () => { rememberOrder(name); put({ sort: name }); } }))}>
          <Icon name="sort" /><span className="scan-wide">{ORDERS[question.order]}</span>
        </MenuButton>
      </div>
      <div className="scan-notes">
        <NotSavedNote change={change} />
        <NotSavedNote change={takeOut} />
        <NotSavedNote change={copy} />
        <NotSavedNote change={clear} />
      </div>
      {groups.length === 0 ? <Empty icon="search" title="No card matches" action={<Button onClick={clearFilters}>Clear filters</Button>} /> : (
        <>
          <div className="scan-select">
            <Button look="quiet" small onClick={() => setTicked(new Set(groups.flatMap((group) => group.items.map(({ id }) => id))))}>Select all {shown}</Button>
            {isFiltered && <span className="small" role="status">{shown} of {cardsOf(items.length)}</span>}
          </div>
          <div className="scan-all"><VirtualList
            id="scan-session" label="Scanned cards" count={groups.length}
            render={(index) => {
              const group = groups[index]!;
              const item = group.items[0]!;
              const name = item.name ?? "Not recognized";
              const count = group.items.length;
              return (
                <Row
                  key={group.key} before={<ItemThumb item={item} />} tip={itemWords(item)}
                  title={<>{name}{count > 1 && <span className="scan-times"> ×{count}</span>}</>}
                  onOpen={() => setChanging([item])}
                  detail={<><ItemPrinting item={item} library={library} /> <ItemMarks item={item} library={library} place={!item.filed} /> <ItemProduct item={item} /></>}
                  select={{ name, checked: group.items.every(({ id }) => ticked.has(id)), onChange: (on) => tick(group, on) }}
                  figure={doubtOf(item) ? <ItemDoubt item={item} /> : <Price price={priceOf(library, item)} narrow />}
                  actions={<MenuButton label={`More for ${name}`} entries={entriesOf(group)} />}
                />
              );
            }}
          /></div>
        </>
      )}
      <SelectionBar count={chosen.length} onClear={() => setTicked(new Set())}>
        {chosen.every(canSayFrom) && <Button onClick={() => setAsking(chosen)}>From product</Button>}
        {!chosen.some(({ filed }) => filed) && <><Button onClick={() => setChanging(chosen)}>Change</Button><Button look="danger" busy={change.busy} onClick={() => remove(chosen)}>Remove</Button></>}
      </SelectionBar>
      {chosen.length === 0 && <div className="scan-all-save"><SaveCards save={save} session={session} ready={ready} target={target} /></div>}
      <ChangeDialog items={changing} library={library} onClose={() => setChanging(undefined)} onDone={() => setTicked(new Set())} />
      <FromDialog items={asking} onClose={() => setAsking(undefined)} onDone={() => setTicked(new Set())} />
      <Dialog open={filtering} onClose={() => setFiltering(false)} title="Filters" actions={<><Button onClick={clearFilters}>Clear filters</Button><Button look="main" onClick={() => setFiltering(false)}>Show {cardsOf(shown)}</Button></>}>
        <Filters options={options} chosen={question.facets} onChange={(name, next) => put({ [name]: next })} />
      </Dialog>
    </Page>
  );
}

function Filters({ options, chosen, onChange }: { options: Record<Facet, FacetOption[]>; chosen: ListQuestion["facets"]; onChange: (name: Facet, value: string | undefined) => void }) {
  return (
    <div className="scan-form">
      {FACETS.filter((name) => options[name].length > 0 || chosen[name]).map((name) => (
        <Select key={name} label={FILTER_LABELS[name]} value={chosen[name] ?? ""} onChange={({ target }) => onChange(name, target.value || undefined)}>
          <option value="">Any</option>
          {options[name].map(({ value, label, count }) => <option key={value} value={value}>{`${label} · ${count}`}</option>)}
        </Select>
      ))}
    </div>
  );
}
