import "./add.css";

import { useQuery } from "@tanstack/react-query";
import { type ReactNode, useMemo, useRef, useState } from "react";

import { messageOf } from "../../api/errors";
import { cardAddress } from "../../data/addresses";
import { summarise } from "../../data/copies";
import { useUndoEntry } from "../../data/lastUndo";
import { idOfPrinting, type Library, printingName, printingPrice } from "../../data/library";
import { collectionName, useOtherCollection } from "../../data/openCollection";
import { useOpenLibrary } from "../../data/openLibrary";
import { evaluate, SORT_LABELS, sortBy } from "../../data/query/evaluate";
import { activeFilters, type Filter, type ResettableFilter } from "../../data/query/filter";
import { overviewQuery, rowPicture } from "../../data/rowPicture";
import { useAddressFilter } from "../../data/useAddressFilter";
import { Button, ButtonLink } from "../../ui/Button";
import { CardTile, type CardTileProps } from "../../ui/CardTile";
import { Chip, Chips } from "../../ui/Chip";
import { CopyMarks } from "../../ui/CopyMarks";
import { Dialog } from "../../ui/Dialog";
import { Places, useDrag, useDrop } from "../../ui/dnd/Places";
import { SearchInput } from "../../ui/Field";
import { counted } from "../../ui/Figures";
import type { ListFilter } from "../../ui/filters/FilterDialog";
import { useFilters } from "../../ui/filters/useFilters";
import { Icon } from "../../ui/Icon";
import { LoadingWall } from "../../ui/Loading";
import { Link } from "../../ui/Link";
import { loadLater } from "../../ui/loadLater";
import { MenuButton } from "../../ui/Menu";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Note } from "../../ui/Note";
import { Empty, Page } from "../../ui/Page";
import { PartsSaved } from "../../ui/PartsSaved";
import { closeMessage, say } from "../../ui/say";
import { signed } from "../../ui/Stepper";
import { reloadPage } from "../../ui/reloadPage";
import { RightClick } from "../../ui/RightClick";
import { useMedia } from "../../ui/useMedia";
import { VirtualWall } from "../../ui/Virtual";
import { CardSummaries } from "../../ui/summary/CardSummaries";
import { takeOuts, type Touched, useAdded } from "./added";
import { type AddedLine, addedLines, AddedMenu, AddedNow } from "./AddedNow";
import { addOperation, type NewCopies, oncePerPrinting, onePerPrinting, stacksInAllLanguages, withoutPrinting } from "./copies";
import { useLines } from "./lines";
import { type Coming, type Kind, onItsWay, passes, printingOfKind, type Source, sourcesOf, sourceToTake } from "./stacks";
import { Facts } from "./StackLine";
import { addStep, type Step, takeStep, useAddCopies } from "./useAddCopies";
import { useNewCopies } from "./useNewCopies";
import { useSort } from "./useSort";

const windows = loadLater(() => import("./windows"));
const FIXED: Partial<Filter> = {};
const MOST_NAMED = 5;
/** These find a card by its copies, so it can leave the list with the last one that fits. */
const OF_COPIES = new Set<ResettableFilter>(["languages", "conditions", "storages", "firstEdition", "copies"]);
const CHIPS: ListFilter[] = ["sets", "rarities"];

/** Every printing there is: a tap adds a copy of it, the minus or a right click takes one out. What was changed stands beside it, to put it right. */
export function Component() {
  const { library, error, retry, open, isOld } = useOpenLibrary();
  const question = useAddressFilter(FIXED);
  const { typed, search, filter, setFilter, clear, serverHits } = question;
  const { sort, entries: sorts } = useSort(question, "name", "add.sort");
  const [copies, setCopies] = useNewCopies(library);
  const [window_, setWindow] = useState<"copies" | "deck" | "all" | "added">();
  /** Copies of several kinds: which one goes is asked, for this printing. */
  const [asked, setAsked] = useState<number>();
  const chosen = useRef(new Map<string, Kind>());
  const none = useRef(0);
  const file = open.file ?? "";
  useOtherCollection(open.file, () => {
    setWindow(undefined);
    setAsked(undefined);
    chosen.current.clear();
  });
  const add = useAddCopies(file);
  const added = useAdded(file);
  const known = useLines();
  const beside = useMedia("(min-width: 1100px)");
  const phone = useMedia("(max-width: 699px)");
  const undo = useUndoEntry();
  /** Where a press can take a card out of the list or to another place in it, its place stays for a moment. */
  const byCopies = activeFilters(filter).some((key) => OF_COPIES.has(key));
  const goes = filter.owned !== "all" || sort.key === "copies" || byCopies;
  const { module: more, failed } = windows.useWindows(window_ !== undefined && window_ !== "added");
  const standsFor = useMemo(() => library && onePerPrinting(library, copies.language), [library, copies.language]);
  const result = useMemo(() => library && standsFor && oncePerPrinting(evaluate(library, { filter, sort, view: "printings", serverHits }), standsFor), [library, standsFor, filter, sort, serverHits]);
  const rows = result?.totals.rows ?? 0;
  const searches = filter.text.trim() !== "";
  const unlisted = useMemo(() => (library && searches ? withoutPrinting(library, evaluate(library, { filter, sort: sortBy("relevance"), view: "cards", serverHits })) : []), [library, searches, filter, serverHits]);
  const filters = useFilters({ library, filter, onChange: setFilter, own: CHIPS, rows: counted(rows, "printing") });
  const lines = useMemo(() => (library ? addedLines(library, added) : { came: [], went: [], added: 0, removed: 0 }), [library, added]);

  if (error) {
    return (
      <Page title="Add or remove">
        <Empty icon="warning" title="The cards could not be loaded" action={<Button look="main" onClick={retry}>Try again</Button>}>Nothing is lost. {messageOf(error)}</Empty>
      </Page>
    );
  }
  if (!library || !result || !standsFor) return <Page title="Add or remove"><LoadingWall code label="Loading the cards" /></Page>;

  /** The same for a printing in every language, so a tile stays the same one when a copy in another language comes or goes. */
  const idOf = (printing: number) => idOfPrinting(library, standsFor[printing]!);
  const addition = (printing: number, quantity = 1, rarity?: string): Step => addStep(file, idOf(printing), addOperation(library, printing, copies, quantity, rarity));
  const addAll = () => add.addAll(Array.from(result.printing, (printing) => addition(printing)), `Added ${counted(rows, "copy")}, one of each`);
  const isFiltered = searches || activeFilters(filter).length > 0;
  const close = () => setWindow(undefined);
  const allLabel = `Add all ${rows.toLocaleString("en-US")}`;
  const startAll = () => (isFiltered ? addAll() : setWindow("all"));
  const canAddAll = rows > 0 && open.file !== null;
  const isChanged = lines.added + lines.removed > 0;
  const sums = <>{lines.added > 0 && <b className="add-more">{signed(lines.added)}</b>}{lines.removed > 0 && <b className="add-less">{signed(-lines.removed)}</b>}</>;
  const addOne = (printing: number) => add.step(addition(printing));
  const keyOfKind = (kind: Kind) => {
    const printing = printingOfKind(library, kind);
    return printing === undefined ? "" : idOf(printing);
  };
  const latest = (key: string) => add.latest(key, library.collection, keyOfKind);
  const sourcesNow = (printing: number) => sourcesOf(library, standsFor, printing, copies, latest(idOf(printing))).filter(({ kind }) => passes(kind, filter)); // whoever filters means those copies
  const takeFromSource = (printing: number, { kind, stack }: Source) => add.step(takeStep(library, file, idOf(printing), kind, stack));
  /** Never guesses: if it is not clear which kind goes, it is asked. */
  const takeOne = (printing: number) => {
    const sources = sourcesNow(printing);
    const source = sourceToTake(sources, chosen.current.get(idOf(printing)));
    if (source) takeFromSource(printing, source);
    else if (sources.length > 0) setAsked(printing);
    else {
      closeMessage(none.current); // many quick presses say it once
      none.current = say(byCopies ? "None that fits the filters" : "None in this collection", { brief: true });
    }
  };
  const stillOut = ({ before, kind }: Touched) => Math.min(0, onItsWay(add.coming.get(keyOfKind(kind)) ?? [], kind) - before);
  /** For a stack that is there, or there again. */
  const comingBack = ({ kind }: Touched) => onItsWay(add.coming.get(keyOfKind(kind)) ?? [], kind);
  /** Until so many are still out, counting what is on its way already. If just that was taken out, this is undone: then its scan comes back too. */
  const putBack = ({ key: stack, was }: AddedLine, out: number) => {
    const { storage_position, ...kind } = was.kind;
    const key = keyOfKind(was.kind);
    const coming = onItsWay(latest(key), was.kind);
    const back = out + was.before - coming;
    if (back <= 0) return;
    const again = { op: "add" as const, ...kind, exact_code: true, not_in_catalog: true, quantity: back, storage_position, purchase_price: was.paid, purchase_date: was.bought };
    const outs = coming === 0 ? takeOuts(file, stack, back) : undefined;
    add.step({ file, key, kind: was.kind, copies: back, operation: outs ? { op: "undo", stack, had: 0, outs, add: again } : again });
  };
  /** From the cards to the list beside them adds a copy, back takes one out. */
  const drop = (item: string, place: string) => {
    const at = item.indexOf(":") + 1;
    if (item.startsWith("tile:") && place === "added") addOne(Number(item.slice(at)));
    else if (item.startsWith("line:") && place === "cards") known.takeOne(item.slice(at));
  };
  const rightClick = (target: Element): boolean => {
    const printing = printingOf(target);
    if (printing === undefined || !open.file) return false;
    takeOne(Number(printing));
    return true;
  };
  const lifted = (item: string) => <Lifted library={library} item={item} lines={[...lines.came, ...lines.went]} />;
  return (
    <Page
      title="Add or remove"
      isOld={isOld}
      intro={<NewIn library={library} file={open.file} copies={copies} onChange={() => setWindow("copies")} />}
      actions={!phone &&
        <div className="add-top">
          <Button disabled={!open.file} onClick={() => setWindow("deck")}><Icon name="sealed" />Structure deck</Button>
          {!beside && <MenuButton label="More" entries={[undo]} />}
        </div>
      }
    >
      <Places lifted={lifted} onDrop={drop}>
      <div className={beside ? "add-page add-page--beside" : "add-page"}>
        <Main>
          <div className="add-bar">
            <SearchInput label="Search all cards" value={typed} onChange={search} />
            <Chips label="Filters"><Chip on={filter.owned === "owned"} onChange={(on) => setFilter({ ...filter, owned: on ? "owned" : "all" })}>Owned</Chip>{filters.chips}</Chips>
            <MenuButton label={`Sort: ${SORT_LABELS[sort.key]}`} entries={sorts}><Icon name="sort" /><span className="add-sort">{SORT_LABELS[sort.key]}</span></MenuButton>
          </div>
          <div className="add-count">
            <span role="status">{counted(rows, "printing")}</span>
            {/* On a phone the button with the changes takes its place, so nothing moves with the first one. */}
            {(!phone || !isChanged) && <span className="add-how">{phone ? "Tap adds one, the minus takes one out." : "A click adds one. A right click or the minus takes one out."}</span>}
            {canAddAll && !phone && <Button small look="quiet" onClick={startAll}>{allLabel}</Button>}
            {!beside && isChanged && <Button small onClick={() => setWindow("added")}>Changed {sums}</Button>}
            {phone && (
              <MenuButton
                label="More"
                entries={[
                  { label: "Add a structure deck", icon: "sealed", disabled: !open.file, onSelect: () => setWindow("deck") },
                  { label: allLabel, icon: "plus", disabled: !canAddAll, onSelect: startAll },
                  "line",
                  undo,
                ]}
              />
            )}
          </div>
          <div className="add-note"><NotSavedNote change={add} allowDismiss /><NotSavedNote change={add.many} /><PartsSaved progress={add.many.progress} /></div>
          {unlisted.length > 0 && (
            <p className="small">
              No printing is known of {unlisted.slice(0, MOST_NAMED).map((card, index) => <span key={card}>{index > 0 && ", "}<Link to={`${cardAddress(library.cards.id[card]!)}?add=1`}>{library.cards.name[card]}</Link></span>)}
              {unlisted.length > MOST_NAMED && ` and ${(unlisted.length - MOST_NAMED).toLocaleString("en-US")} more`}. Tap a name to add a copy with the code on the card.
            </p>
          )}
          {rows > 0
            ? (
              <RightClick run={rightClick}><CardSummaries library={library} copiesOf={(printing) => stacksInAllLanguages(library, standsFor, printing)}>
                <VirtualWall
                  id="add"
                  label="Printings"
                  count={rows}
                  keyAt={goes ? (row) => idOf(result.printing[row]!) : undefined}
                  render={(row) => <PrintingTile key={idOf(result.printing[row]!)} library={library} printing={result.printing[row]!} standsFor={standsFor} coming={add.coming} first={row < 14} lifts={beside} onAdd={open.file ? () => addOne(result.printing[row]!) : undefined} onTake={() => takeOne(result.printing[row]!)} />}
                />
              </CardSummaries></RightClick>
            )
            : <Empty icon="search" title="No card matches" action={<Button onClick={clear}>Clear search and filters</Button>} />}
        </Main>
        {beside && (
          <Beside>
            <div className="add-beside-head"><h2 id="added-now">Changed now</h2><AddedMenu file={file} empty={!isChanged} /></div>
            <AddedNow library={library} file={file} added={added} lines={known} stillOut={stillOut} comingBack={comingBack} putBack={putBack} lifts />
            <WholeLink />
          </Beside>
        )}
      </div>
      </Places>
      {filters.dialogs}
      <Dialog open={window_ === "added"} onClose={close} title="Changed now" actions={<><AddedMenu file={file} empty={!isChanged} /><Button onClick={close}>Done</Button></>}>
        <AddedNow library={library} file={file} added={added} lines={known} stillOut={stillOut} comingBack={comingBack} putBack={putBack} />
        <WholeLink />
      </Dialog>
      <Dialog open={asked !== undefined} onClose={() => setAsked(undefined)} title="Take out which copy?">
        {asked !== undefined && (
          <>
            <p className="small">There are several kinds of {library.cards.name[library.printings.card[asked]!]}, and none is like your new copies. The next ones of this card go from the same kind.</p>
            <ul className="add-which">
              {sourcesNow(asked).map((source) => (
                <li key={JSON.stringify(source.kind)}>
                  <button
                    type="button"
                    onClick={() => {
                      chosen.current.set(idOf(asked), source.kind);
                      takeFromSource(asked, source);
                      setAsked(undefined);
                    }}
                  >
                    <span className="add-line"><Facts code={source.kind.set_code} rarity={library.rarities[library.printings.rarity[asked]!]!} traits={source.traits} /></span>
                    <b>{counted(source.copies, "copy")}</b>
                  </button>
                </li>
              ))}
            </ul>
          </>
        )}
      </Dialog>
      {failed && window_ && window_ !== "added" && <Note kind="bad" action={<Button small onClick={reloadPage}>Reload the page</Button>}>This window could not be loaded.</Note>}
      {more && (
        <>
          <more.NewCopiesDialog open={window_ === "copies"} library={library} copies={copies} onChoose={setCopies} onClose={close} />
          <more.AddAllDialog open={window_ === "all"} count={rows} onAdd={addAll} onClose={close} />
          <more.DeckDialog
            open={window_ === "deck"}
            library={library}
            copies={copies}
            onAdd={(title, cards) => add.addAll(cards.map(({ printing, rarity, quantity }) => addition(printing, quantity, rarity)), `Added ${counted(cards.reduce((sum, { quantity }) => sum + quantity, 0), "copy")} from ${title}`)}
            onClose={close}
          />
        </>
      )}
    </Page>
  );
}

const printingOf = (target: Element) => (target.closest(".tile-look") ? undefined : target.closest<HTMLElement>("[data-printing]")?.dataset.printing);

const Main = ({ children }: { children: ReactNode }) => <div className="add-main" {...useDrop("cards")}>{children}</div>;
const Beside = ({ children }: { children: ReactNode }) => <aside className="add-beside" aria-labelledby="added-now" {...useDrop("added")}>{children}</aside>;

/** The card under the mouse while it is dragged. */
function Lifted({ library, item, lines }: { library: Library; item: string; lines: readonly AddedLine[] }) {
  const overview = useQuery(overviewQuery).data;
  const { cards, printings, stacks } = library;
  const rest = item.slice(item.indexOf(":") + 1);
  const stack = lines.find(({ key }) => key === rest)?.stack;
  const printing = item.startsWith("tile:") ? Number(rest) : stack === undefined ? undefined : stacks.printing[stack]!;
  if (printing === undefined) return null;
  const card = printings.card[printing]!;
  const { address } = rowPicture(library, overview, card, printing, stack === undefined ? [] : [stack], { asCard: false, ownScans: false });
  return <span className={address ? "add-lifted art" : "add-lifted art art--none"}>{address ? <img src={address} alt="" /> : cards.name[card]}</span>;
}

const WholeLink = () => <ButtonLink to="/add/collection"><Icon name="edit" />Change or remove many</ButtonLink>;

/** Where new copies go and what they are: always in view, because every tap follows it. */
function NewIn({ library, file, copies: { language, condition, firstEdition, storage }, onChange }: { library: Library; file: string | null | undefined; copies: NewCopies; onChange: () => void }) {
  const { vocabulary } = library;
  const traits = {
    language: vocabulary.languages.find(({ id }) => id === language) ?? { id: language, label: language },
    condition: vocabulary.conditions.find(({ id }) => id === condition) ?? { id: condition, label: condition, short: condition },
    firstEdition,
  };
  return (
    <div className="add-new">
      {file ? <span>New in <b>{collectionName(file)}</b></span> : <span>There is no collection yet.</span>}
      {file && <><CopyMarks traits={traits} always /><span className="add-edition">{firstEdition ? "1st edition" : "Unlimited"}</span><span className="add-new-place"><Icon name="storage" /><span>{storage ?? "No storage"}</span></span></>}
      <Button small look="quiet" onClick={onChange}>{file ? "Change" : "Create one"}</Button>
    </div>
  );
}

function PrintingTile({ library, printing, standsFor, coming, first, lifts, onAdd, onTake }: { library: Library; printing: number; standsFor: Int32Array; coming: ReadonlyMap<string, readonly Coming[]>; first: boolean; lifts: boolean; onAdd: (() => void) | undefined; onTake: () => void }) {
  const { cards, printings, rarities } = library;
  const overview = useQuery(overviewQuery).data;
  // Only the mouse drags here: a finger held on a tile shows its words, and moves the page.
  const { onTouchStart: _, ...drag } = useDrag(lifts && onAdd ? `tile:${printing}` : undefined) as ReturnType<typeof useDrag> & { onTouchStart?: unknown };
  const mark = { "data-printing": printing };
  const card = printings.card[printing]!;
  const name = cards.name[card]!;
  const code = printings.code[printing]!;
  const rarity = rarities[printings.rarity[printing]!]!;
  const stacks = stacksInAllLanguages(library, standsFor, printing);
  const owned = stacks.reduce((sum, stack) => sum + library.stacks.quantity[stack]!, 0) + (coming.get(idOfPrinting(library, standsFor[printing]!)) ?? []).reduce((sum, { copies }) => sum + copies, 0);
  return (
    <CardTile
      name={name}
      to={cardAddress(cards.id[card]!, printingName(library, printing), "printing")}
      picture={rowPicture(library, overview, card, printing, [], { asCard: false, ownScans: false }).address}
      press={onAdd && { label: `Add ${name}, ${code}, ${rarity.label}. ${owned === 0 ? "None" : counted(owned, "copy")} in the collection`, run: onAdd }}
      count={owned}
      take={onAdd && { label: `Remove one ${name}, ${code}, ${rarity.label}`, run: onTake }}
      rarity={rarity}
      price={printingPrice(library, printing)}
      code={code}
      copies={summarise(library, stacks)}
      first={first}
      drag={{ ...drag, ...mark } as CardTileProps["drag"]}
    />
  );
}
