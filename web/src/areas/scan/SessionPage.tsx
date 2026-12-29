import "./scan.css";

import { useQuery } from "@tanstack/react-query";
import { useDeferredValue, useMemo, useState } from "react";

import { messageOf } from "../../api/errors";
import { cardAddress, cardPicture } from "../../data/addresses";
import { textsQuery } from "../../data/catalog";
import { useChoice } from "../../data/choice";
import { preferencesQuery } from "../../data/preferences";
import { FILTER_LABELS } from "../../data/query/filter";
import { cardsOf, type Item, itemsQuery, rarityOf, type ScanSession, sessionQuery, useScanNews } from "../../data/scan";
import { Button, ButtonLink } from "../../ui/Button";
import { CardTile } from "../../ui/CardTile";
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
import { RangeField } from "../../ui/RangeField";
import { Row } from "../../ui/Row";
import { Segmented } from "../../ui/Segmented";
import { SelectionBar } from "../../ui/SelectionBar";
import { useAddress } from "../../ui/useAddress";
import { useArrived } from "../../ui/useArrived";
import { useMedia } from "../../ui/useMedia";
import { VirtualList, VirtualWall } from "../../ui/Virtual";
import { priceOf, seen, useClear, useSave, useItemsChange, useOneMore, useTakeOut } from "./data";
import { DeleteAll } from "./DeleteAll";
import { exportSession } from "./export";
import { FromDialog } from "./FromDialog";
import { ChangeDialog } from "./ItemDialog";
import { ItemDoubt, ItemMarks, ItemPrinting, ItemProduct, ItemThumb, itemWords, SeenAgain } from "./ItemRow";
import { byPack, canSayFrom, doubtOf, type Facet, type FacetOption, FACETS, type Group, isUncertain, type ListQuestion, listed, type Order, orderIn, ORDERS, optionsOf, type RangeName, RANGES, rangesIn, rangeText, rangeWords, rememberOrder, valueOf } from "./list";
import { Packs } from "./Packs";
import { rightClick } from "./rightClick";
import { SaveCards } from "./SaveCards";
import { type Target, useTarget } from "./useTarget";

/** Always there; every other filter gets a chip once it is set. */
const CHIPS: readonly Facet[] = ["rarities", "sets"];
const LOOKS = ["tiles", "list"] as const;
/** Where the sliders end; more can be typed. */
const ENDS: Record<RangeName, { min: number; max: number; step?: number }> = {
  level: { min: 0, max: 13 }, attack: { min: 0, max: 5000, step: 100 }, defense: { min: 0, max: 5000, step: 100 }, price: { min: 0, max: 200 }, copies: { min: 1, max: 20 },
};

export function Component() {
  useScanNews();
  const session = useQuery(sessionQuery);
  const items = useQuery(itemsQuery);
  const target = useTarget();
  const preferences = useQuery(preferencesQuery); // pictures or a list, chosen last
  const arrived = useArrived(!target.arrived, preferences.isPending, target.library?.prices === "loading");
  const save = useSave();
  const back = <ButtonLink to="/scan"><Icon name="camera" />Scan more</ButtonLink>;
  if (session.data && items.data && (arrived || items.data.length === 0)) return items.data.length > 0 ? <All save={save} session={session.data} items={items.data} target={target} /> : (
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

function useListQuestion(inPacks: boolean) {
  const [params, setParams] = useAddress();
  const [text, setText] = useState(params.get("q") ?? "");
  const wanted = useDeferredValue(text);
  const question = useMemo<ListQuestion>(() => {
    return {
      text: wanted,
      order: orderIn(params.get("sort")),
      uncertain: params.has("uncertain"),
      facets: Object.fromEntries(FACETS.flatMap((name) => (params.get(name) ? [[name, params.get(name)!]] : []))),
      ranges: rangesIn(params),
      inPacks,
    };
  }, [params, wanted, inPacks]);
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
      put(Object.fromEntries([...FACETS, ...RANGES, "q", "uncertain"].map((name) => [name, undefined])));
    },
  };
}

function All({ save, session, items, target }: { save: ReturnType<typeof useSave>; session: ScanSession; items: Item[]; target: Target }) {
  const { library } = target;
  const [inPacks, setInPacks] = useChoice("scan.packs", true);
  const { question, text, search, put, clear: clearFilters } = useListQuestion(inPacks);
  const [filtering, setFiltering] = useState(false);
  const [changing, setChanging] = useState<readonly Item[]>();
  const [asking, setAsking] = useState<readonly Item[]>();
  const takeOut = useTakeOut();
  const [look, setLook] = useChoice("scan.look", "tiles", LOOKS);
  const [selecting, setSelecting] = useState(false);
  const [ticked, setTicked] = useState<ReadonlySet<string>>(new Set());
  // Only once somebody searches: they are the largest part of the catalog.
  const { data: texts } = useQuery({ ...textsQuery(library?.version ?? ""), enabled: library !== undefined && question.text.trim() !== "" });
  const groups = useMemo(() => listed(items, question, library, texts?.text, (item) => priceOf(library, item)), [items, library, question, texts]);
  const options = useMemo(() => optionsOf(items, library), [items, library]);
  const ready = useMemo(() => items.filter(({ state }) => state === "ready"), [items]);
  const value = useMemo(() => valueOf(ready, (item) => priceOf(library, item)), [ready, library]);
  const stopSelecting = () => {
    setTicked(new Set());
    setSelecting(false);
  };
  const clear = useClear();
  const change = useItemsChange(() => stopSelecting());
  const copy = useOneMore();
  const byId = useMemo(() => new Map(items.map((item) => [item.id, item])), [items]);
  const chosen = [...ticked].flatMap((id) => byId.get(id) ?? []);
  const unsaved = chosen.filter(({ filed }) => !filed); // the others are in the collection
  const shown = groups.reduce((sum, group) => sum + group.items.length, 0);
  const uncertain = items.filter(isUncertain).length;
  const { ranges = {} } = question;
  const packs = useMemo(() => byPack(groups), [groups]);
  const isFiltered = Object.keys(ranges).length > 0 || question.text.trim() !== "" || question.uncertain || Object.keys(question.facets).length > 0;
  const saved = items.filter(({ filed }) => filed).length;
  const isPhone = useMedia("(max-width: 699px)");
  const remove = (gone: readonly Item[]) => (gone[0]?.filed ? takeOut.run(gone[0]) : change.run({ action: "remove", items: seen(gone) }));
  const remove1 = ({ items: [first] }: Group) => () => remove([first!]);
  const select = (next: ReadonlySet<string>) => {
    setTicked(next);
    if (next.size > 0) setSelecting(true);
  };
  const tick = (group: Group, on: boolean) => {
    const next = new Set(ticked);
    for (const { id } of group.items) {
      if (on) next.add(id);
      else next.delete(id);
    }
    select(next);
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

  const row = (group: Group, inPack: boolean) => {
    const item = group.items[0]!;
    const name = item.name ?? "Not recognized";
    const count = group.items.length;
    return (
      <Row
        key={group.key} before={<ItemThumb item={item} />} tip={itemWords(item)} mouse={rightClick(remove1(group))}
        title={<>{name}{count > 1 && <span className="scan-times"> ×{count}</span>}</>}
        onOpen={() => setChanging([item])}
        detail={<><ItemPrinting item={item} library={library} /> <ItemMarks item={item} library={library} place={!item.filed} /> <ItemProduct item={item} inPack={inPack} onChange={() => setAsking(group.items)} /> {group.items.filter(({ seen_again: again }) => again !== null).slice(0, 1).map((one) => <SeenAgain key={one.id} item={one} onOneMore={() => copy.run({ ...one, again: one.seen_again })} />)}</>}
        select={{ name, checked: group.items.every(({ id }) => ticked.has(id)), onChange: (on) => tick(group, on) }}
        figure={doubtOf(item) ? <ItemDoubt item={item} /> : <Price price={priceOf(library, item)} narrow />}
        actions={<MenuButton label={`More for ${name}`} entries={entriesOf(group)} />}
      />
    );
  };
  const tile = (group: Group, index: number) => {
    const item = group.items[0]!;
    const name = item.name ?? "Not recognized";
    const doubt = doubtOf(item);
    const rarity = doubt ? undefined : rarityOf(library, item.rarity);
    const code = doubt?.[0] ?? item.set_code;
    return (
      <CardTile
        key={group.key} name={name} count={group.items.length} first={index < 14} showPrice={!doubt} price={priceOf(library, item)}
        to={item.card_id === null ? `/review?card=${item.id}` : cardAddress(item.card_id)}
        picture={item.image_id === null ? (item.card_url ?? undefined) : cardPicture(item.image_id)}
        {...(rarity && { rarity })} {...(code && { code })} {...(group.items.some(({ seen_again: again }) => again !== null) && { facts: "Seen again" })}
        press={{ label: `Look at ${name}${doubt ? `, ${doubt[0]}` : ""}`, run: () => setChanging([item]) }}
        select={selecting ? { checked: group.items.every(({ id }) => ticked.has(id)), onChange: (on) => tick(group, on) } : undefined}
        onHold={() => tick(group, true)} drag={rightClick(remove1(group))}
      />
    );
  };
  const list = (id: string, label: string, some: readonly Group[], inPack: boolean) => (look === "tiles"
    ? <VirtualWall id={id} label={label} count={some.length} keyAt={(index) => keptAs(some[index]!)} render={(index) => tile(some[index]!, index)} />
    : <VirtualList id={id} label={label} count={some.length} keyAt={(index) => keptAs(some[index]!)} render={(index) => row(some[index]!, inPack)} />);

  // Beside the pictures there is no room on a phone, so it stands above them and stays there.
  const saving = chosen.length === 0 && <div className="scan-all-save"><SaveCards save={save} session={session} ready={ready} target={target} /></div>;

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
      {isPhone && saving}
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
          {RANGES.flatMap((name) => (ranges[name] ? <FilterChip key={name} label={FILTER_LABELS[name]} value={`${FILTER_LABELS[name]} ${rangeWords(ranges[name])}`} onOpen={() => setFiltering(true)} onClear={() => put({ [name]: undefined })} /> : []))}
          <Button look="quiet" small aria-haspopup="dialog" onClick={() => setFiltering(true)}><Icon name="filter" />All filters</Button>
        </Chips>
        <MenuButton label={`Sort: ${ORDERS[question.order]}`} entries={[
          ...(Object.keys(ORDERS) as Order[]).map((name) => ({ label: ORDERS[name], checked: name === question.order, onSelect: () => { rememberOrder(name); put({ sort: name }); } })),
          ...(packs ? ["line" as const, { label: "Pack by pack", checked: inPacks, onSelect: () => setInPacks(!inPacks) }] : []),
        ]}>
          <Icon name="sort" /><span className="scan-wide">{ORDERS[question.order]}</span>
        </MenuButton>
        <Segmented label="Look" value={look} onChange={setLook} options={[{ value: "tiles", label: <><Icon name="cards" /><span className="sr">Pictures</span></> }, { value: "list", label: <><Icon name="list" /><span className="sr">List</span></> }]} />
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
            {/* First, because the other one is only there with pictures: the look may be known late, and then this one would move. */}
            <Button look="quiet" small onClick={() => select(new Set(groups.flatMap((group) => group.items.map(({ id }) => id))))}>Select all {shown}</Button>
            {look === "tiles" && <Button look="quiet" small aria-pressed={selecting} onClick={() => (selecting ? stopSelecting() : setSelecting(true))}>{selecting ? "Done" : "Select"}</Button>}
            {isFiltered && <span className="small" role="status">{shown} of {cardsOf(items.length)}</span>}
            <DeleteAll items={items} clear={clear} onDelete={stopSelecting} />
          </div>
          <div className="scan-all">
            {packs && inPacks ? (
              <Packs packs={packs} look={look}>{(pack, label) => list(`scan-session ${pack.key}`, label, pack.groups, true)}</Packs>
            ) : list("scan-session", "Scanned cards", groups, false)}
          </div>
        </>
      )}
      <SelectionBar count={chosen.length} onClear={stopSelecting}>
        {chosen.every(canSayFrom) && <Button onClick={() => setAsking(chosen)}>From product</Button>}
        {!chosen.some(({ filed }) => filed) && <Button onClick={() => setChanging(chosen)}>Change</Button>}
        {unsaved.length > 0 && <Button look="danger" busy={change.busy} onClick={() => remove(unsaved)}>Remove{unsaved.length < chosen.length && ` ${unsaved.length}`}</Button>}
      </SelectionBar>
      {!isPhone && saving}
      <ChangeDialog items={changing} library={library} onClose={() => setChanging(undefined)} onDone={stopSelecting} />
      <FromDialog items={asking} onClose={() => setAsking(undefined)} onDone={stopSelecting} />
      <Dialog open={filtering} onClose={() => setFiltering(false)} title="Filters" actions={<><Button onClick={clearFilters}>Clear filters</Button><Button look="main" onClick={() => setFiltering(false)}>Show {cardsOf(shown)}</Button></>}>
        <Filters options={options} question={question} onChange={(name, next) => put({ [name]: next })} />
      </Dialog>
    </Page>
  );
}

/** A line stays the same one when its card is recognized or another copy joins it: the key of its first card. */
const keptAs = ({ items }: Group): string => items.reduce((first, item) => (item.created_at < first.created_at ? item : first)).id;

function Filters({ options, question: { facets: chosen, ranges = {} }, onChange }: { options: Record<Facet, FacetOption[]>; question: ListQuestion; onChange: (name: Facet | RangeName, value: string | undefined) => void }) {
  return (
    <div className="scan-form">
      {FACETS.filter((name) => options[name].length > 0 || chosen[name]).map((name) => (
        <Select key={name} label={FILTER_LABELS[name]} value={chosen[name] ?? ""} onChange={({ target }) => onChange(name, target.value || undefined)}>
          <option value="">Any</option>
          {options[name].map(({ value, label, count }) => <option key={value} value={value}>{`${label} · ${count}`}</option>)}
        </Select>
      ))}
      {RANGES.map((name) => (
        <RangeField
          key={name} label={name === "price" ? "Price today, in euro" : FILTER_LABELS[name]} {...ENDS[name]} value={{ from: ranges[name]?.min ?? null, to: ranges[name]?.max ?? null }}
          onChange={({ from, to }) => onChange(name, rangeText({ min: from ?? undefined, max: to ?? undefined }))}
        />
      ))}
    </div>
  );
}
