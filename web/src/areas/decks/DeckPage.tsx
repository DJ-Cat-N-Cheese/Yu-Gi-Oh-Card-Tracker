import "./decks.css";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useDeferredValue, useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import { useNavigate, useParams } from "react-router";

import { api, take } from "../../api/client";
import { ApiError, messageOf } from "../../api/errors";
import { limitsOf, NO_LIMITS } from "../../data/banLists";
import { useChange } from "../../data/change";
import { useChoice } from "../../data/choice";
import { stacksOfCard } from "../../data/copies";
import type { Library } from "../../data/library";
import { sayDone } from "../../data/undo";
import { useOwnedLibrary } from "../../data/openLibrary";
import { Button, ButtonLink, IconButton } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { Board, type Drop } from "../../ui/dnd/Board";
import { Icon } from "../../ui/Icon";
import { Loading } from "../../ui/Loading";
import { MenuButton } from "../../ui/Menu";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Empty, Page } from "../../ui/Page";
import { say } from "../../ui/say";
import { Tabs } from "../../ui/Tabs";
import { useAddress } from "../../ui/useAddress";
import { useAddressTab } from "../../ui/useAddressTab";
import { useArrived } from "../../ui/useArrived";
import { AddCards, useAddSearch } from "./AddCards";
import { CardWindow, type OpenCard } from "./CardWindow";
import { CardHint } from "./CardHint";
import { useDeckChoices, useOpenedDeck } from "./choices";
import { ALL_COLLECTIONS, banListQuery, changedDay, type CountFrom, type Deck, deckAddress, deckName, deckQuery, decksQuery, folderName, type Listed, NO_STORAGE, noteLists, oneOf, otherPlaces, type Place, placeOf, playAddress, sayDeleted, type Summary, summaryQuery } from "./data";
import { add, type Changed, copies as copiesInDeck, lookIn, missingPerStack, move, reorder, type Section, SECTIONS, setCopies, sorted, stacks, stepWords } from "./deck";
import { DeckBoard, type Moving, readStack, SECTION_NAMES, type View, VIEWS } from "./DeckBoard";
import { DetailsDialog, ExportDialog, MoveDecksDialog, RenameDeckDialog } from "./DeckDialogs";
import { allTags } from "./deckList";
import { Kinds } from "./DeckRow";
import { PullListTab, StatsTab, TestHandTab } from "./DeckTabs";
import { BanListDialog, CountDialog, SaveListDialog } from "./DeckTools";
import { missingCost, problemText, verdict, worth } from "./rules";
import type { LastChange } from "./deckSession";
import { SuggestionsTab } from "./Suggestions";
import type { TestHand } from "./testHand";
import { useDeckCards } from "./useDeckCards";

export function Component() {
  const path = useParams()["*"] ?? "";
  const place = useMemo(() => placeOf(path), [path]);
  const go = useNavigate();
  const { data: deck, error, refetch, isFetchedAfterMount } = useQuery(deckQuery(place));
  const { library, error: noLibrary, retry } = useOwnedLibrary();
  const name = deckName(place.filename);
  const isMissing = error instanceof ApiError && error.status === 404;
  const isThere = deck !== undefined && !isMissing;
  // An answer from before does not count: after Undo of a rename the deck is back, though it was missing a moment ago.
  const isGone = isMissing && isFetchedAfterMount;
  useEffect(() => {
    if (isThere) otherPlaces.seen(place);
    const other = isGone && otherPlaces.insteadOf(place);
    if (other) void go(deckAddress(other), { replace: true }); // its new name was undone, or given again
  }, [isThere, isGone, place, go]);
  if (isGone) {
    return <Page title={name}><Empty icon="decks" title="There is no such deck" action={<ButtonLink look="main" to="/decks">All decks</ButtonLink>}>It was deleted, moved or renamed.</Empty></Page>;
  }
  const failed = error ?? noLibrary;
  // What is there stays: it may have changes that are not saved yet.
  if (failed && !(deck && library)) {
    const again = () => {
      retry();
      void refetch();
    };
    return <Page title={name}><Empty icon="warning" title="The deck could not be loaded" action={<Button look="main" onClick={again}>Try again</Button>}>Nothing is lost. {messageOf(failed)}</Empty></Page>;
  }
  if (!deck || !library) return <Page title={name}><Loading lines={8} label="Loading the deck" /></Page>;
  // By its name on the disk: the address may be written another way.
  return <Editor key={`${deck.folder}/${deck.filename}`} place={{ folder: deck.folder, filename: deck.filename }} deck={deck} library={library} />;
}

const WIDE = "(min-width: 1100px)";
const media = () => window.matchMedia(WIDE);
const watchWide = (listener: () => void) => {
  const query = media();
  query.addEventListener("change", listener);
  return () => query.removeEventListener("change", listener);
};

const copiesIn = (cards: readonly number[], passcode: number) => cards.filter((other) => other === passcode).length;

const TABS = ["deck", "hand", "pull", "stats", "suggestions"] as const;
type Open = "adding" | "rename" | "move" | "details" | "export" | "list" | "save-list" | "count";

function Editor({ place, deck, library }: { place: Place; deck: Deck; library: Library }) {
  const client = useQueryClient();
  const go = useNavigate();
  const wide = useSyncExternalStore(watchWide, () => media().matches);
  const [tab, setTab] = useAddressTab(TABS, "deck");
  const [params, setParams] = useAddress();
  const [kept, keep] = useChoice("decks.look", "tiles", VIEWS);
  const view = VIEWS.find((one) => one === params.get("look")) ?? kept;
  const setView = (next: View) => {
    keep(next);
    setParams((before) => {
      const address = new URLSearchParams(before);
      address.set("look", next);
      return address;
    }, { replace: true, preventScrollReset: true });
  };
  const choices = useDeckChoices();
  useOpenedDeck(place);
  const { from } = choices;
  const { collection, storage } = from;
  const state = useDeckCards(place, deck);
  const { cards, locked, unsaved, change, session } = state;
  const [open, setOpen] = useState<Open>();
  const [card, setCard] = useState<OpenCard>();
  const [moving, setMoving] = useState<Moving>();
  const [search, setSearch] = useAddSearch();
  const [hand, setHand] = useState<{ main: readonly number[]; hand: TestHand }>();

  const look = useMemo(() => lookIn(library), [library]);
  const about = deck.metadata;
  const wanted = about?.banlist ?? choices.banlist ?? "";
  const counted = useDeferredValue(cards);
  const { data: summary, error: notCounted } = useQuery({ ...summaryQuery(counted, from, wanted || undefined, about?.chosen_cover_id ?? null), enabled: choices.ready });
  const arrived = useArrived(!summary && !notCounted);
  const list = summary?.legality.banlist;
  const { data: listed } = useQuery({ ...banListQuery(list ?? ""), enabled: !!list });
  const limits = useMemo(() => (list && listed ? limitsOf(library, listed) : NO_LIMITS), [library, list, listed]);
  const missing = useMemo(() => (collection ? missingPerStack(cards, ownedIn(library, storage), look) : undefined), [cards, library, collection, storage, look]);

  useEffect(() => {
    if (!moving) return;
    const end = (event: KeyboardEvent) => event.key === "Escape" && setMoving(undefined);
    window.addEventListener("keydown", end);
    return () => window.removeEventListener("keydown", end);
  }, [moving]);

  const nameOf = (passcode: number) => look(passcode)?.name ?? `Card ${passcode}`;
  useEffect(() => {
    session.sayWith((before, after) => stepWords(before, after, (passcode) => look(passcode)?.name ?? `Card ${passcode}`, SECTION_NAMES));
  }, [session, look]);
  /** `kind`: presses with the same one, shortly after each other, are one step. `done`: what happened to how many copies. */
  const apply = (changed: Changed | undefined, passcode: number, kind: string, done?: (copies: string) => string) => {
    if (locked) return;
    if (!changed) return void say("This area holds no more cards");
    const step = session.step(changed.deck, kind);
    if (!step) return;
    const notes = changed.notes.map((note) =>
      note.code === "moved" ? `${nameOf(passcode)} belongs in the ${SECTION_NAMES[note.to]}. It was put there`
        : note.code === "copies" ? `${nameOf(passcode)}: ${note.now} copies, ${note.allowed} allowed`
          : `The ${SECTION_NAMES[note.section]} has ${note.now} cards, more than allowed`);
    const copies = Math.max(...SECTIONS.map((section) => Math.abs(copiesIn(step.to[section], passcode) - copiesIn(step.from[section], passcode))));
    if (notes.length > 0) session.tell(step, notes.join(". "));
    else if (done) session.tell(step, done(copies > 1 ? `${copies} ${nameOf(passcode)}` : nameOf(passcode)));
  };
  const addCard = (passcode: number, section: Section, at?: number) => apply(add(cards, passcode, section, look, limits.allowed(passcode), at), passcode, `add ${passcode}`, (copies) => `${copies} added`);
  const countOf = ({ section, passcode }: OpenCard) => copiesIn(cards[section], passcode);
  const setCount = (at: OpenCard, to: number) =>
    apply(setCopies(cards, at.passcode, at.section, to, look, limits.allowed(at.passcode)), at.passcode, `count ${at.section} ${at.passcode}`, to < countOf(at) ? (copies) => `${copies} taken out` : undefined);
  const placeCard = (id: string, to: Section, before?: string) => {
    const taken = readStack(id);
    const next = before === undefined ? undefined : readStack(before)?.passcode;
    if (!taken) return addCard(Number(id.split(":")[1]), to, next === undefined ? undefined : cards[to].indexOf(next));
    const { section, passcode } = taken;
    if (section === to) return void session.step(reorder(cards, passcode, section, next), `order ${section} ${passcode}`);
    const at = next === undefined ? -1 : cards[to].indexOf(next);
    apply(move(cards, section, cards[section].lastIndexOf(passcode), to, look, at < 0 ? undefined : at), passcode, `move ${passcode} to ${to}`, (copies) => `${copies} moved to the ${SECTION_NAMES[to]}`);
  };
  const onDrop = (id: string, to: Drop | undefined) => {
    if (to) return placeCard(id, to.area as Section, to.before);
    const taken = readStack(id);
    if (taken) setCount(taken, countOf(taken) - 1);
  };
  const onOpen = (id: string) => {
    if (!moving) return setCard(readStack(id));
    if (!moving.picked) return setMoving({ picked: id });
    if (moving.picked !== id) placeCard(moving.picked, readStack(id)!.section, id);
    setMoving({ picked: undefined });
  };

  const duplicate = useChange({
    send: (_: Place, once) => take(api.POST("/api/v1/decks/{filename}/duplicate", { params: { path: { filename: place.filename }, query: { folder: place.folder } }, body: {}, headers: once })),
    refreshes: ["decks"],
    onSaved: (made) => {
      if (!made) return;
      sayDone(client, `This is the copy, ${deckName(made.filename)}`, made);
      void go(deckAddress(made));
    },
  });
  const lists = useRef<Listed>(new Map());
  const remove = useChange({
    send: (_: Place, once) => {
      noteLists(client, lists.current);
      return take(api.POST("/api/v1/decks/bulk-delete", { body: { decks: [place] }, headers: once }));
    },
    refreshes: ["decks"],
    onSaved: (result) => {
      if (result && result.errors.length > 0) return void say(`${deckName(place.filename)} not deleted. ${result.errors[0]!.error}`, { bad: true });
      void go("/decks");
      sayDeleted(client, `${deckName(place.filename)} deleted`, oneOf([place]), result?.undo_id, lists.current);
    },
  });

  // A name or folder may only change when everything is saved: a later save would bring the old deck back.
  const settled = !unsaved && !change.busy && !change.problem;
  const waits = settled ? {} : { disabled: true, hint: "Saving first" };
  const rules = summary && verdict(summary.legality);
  const listChosen = summary?.legality.banlist ?? undefined;
  const close = () => setOpen(undefined);
  const counting = from.collection !== undefined;
  const hinting = { library, counting, needed: (passcode: number) => copiesInDeck(cards, passcode, look) };
  const panel = <CardHint {...hinting}><AddCards library={library} cards={cards} look={look} limits={limits} locked={locked} counting={counting} search={search} onSearch={setSearch} onAdd={(passcode, section) => addCard(passcode, section)} drag={wide} /></CardHint>;
  /** Beside the deck there is room to look for cards; the other tabs use the whole width. */
  const beside = wide && tab === "deck";
  const total = cards.main.length + cards.extra.length + cards.side.length;

  return (
    <Page
      title={deckName(place.filename)}
      intro={
        <span className="decks-intro">
          <span>{folderName(place.folder)}</span>
          <span className="decks-deck-counts"><Icon name="decks" /><span className="sr">Main, Extra and Side Deck: </span>{cards.main.length} / {cards.extra.length} / {cards.side.length}</span>
          <span role="status">{change.problem ? "Not saved" : settled ? "Saved" : "Saving"}</span>
        </span>
      }
      actions={
        <>
          <span className="decks-undo">
            <IconButton icon="undo" label="Undo" disabled={!state.canUndo || locked} onClick={session.undo} />
            <IconButton icon={REDO} label="Redo" disabled={!state.canRedo || locked} onClick={session.redo} />
          </span>
          {!wide && <Button look="main" onClick={() => setOpen("adding")}><Icon name="plus" />Add cards</Button>}
          <ButtonLink to={playAddress(place)}><Icon name="play" /><span className="decks-play">Playtest</span></ButtonLink>
          <MenuButton
            label="More"
            entries={[
              { label: "Move cards", icon: "forward", disabled: locked, onSelect: () => { setTab("deck"); setMoving({ picked: undefined }); } },
              ...(["main", "extra", "side"] as const).map((section) => ({
                label: `Sort ${SECTION_NAMES[section]}`, icon: "sort" as const, disabled: locked || cards[section].length < 2,
                onSelect: () => apply({ deck: sorted(cards, section, look), notes: [] }, 0, `sort ${section}`, () => `${SECTION_NAMES[section]} sorted`),
              })),
              "line",
              { label: "Which ban list", icon: "check", onSelect: () => setOpen("list") },
              { label: "Save ban list as", icon: "copies", disabled: !listChosen, onSelect: () => setOpen("save-list") },
              { label: "Count cards from", icon: "storage", onSelect: () => setOpen("count") },
              "line",
              { label: "Tags, cover, notes", icon: "tag", onSelect: () => setOpen("details") },
              { label: "Rename", icon: "edit", onSelect: () => setOpen("rename"), ...waits },
              { label: "Move to folder", icon: "forward", onSelect: () => setOpen("move"), ...waits },
              { label: "Duplicate", icon: "copies", onSelect: () => duplicate.run(place), ...waits },
              { label: "Export", icon: "download", onSelect: () => setOpen("export"), ...waits },
              "line",
              { label: "Delete", icon: "trash", danger: true, onSelect: () => remove.run(place), ...waits },
            ]}
          />
        </>
      }
    >
      <div className="decks-notes">
        <NotSavedNote change={change} />
        <NotSavedNote change={duplicate} />
        <NotSavedNote change={remove} />
        {state.conflict && (
          <Note kind="warn" action={<><Button small onClick={session.takeTheirs}>Take theirs</Button><Button small onClick={session.keepMine}>Keep mine</Button></>}>
            This deck was changed elsewhere, and your last change does not fit any more. Nothing was saved over it.
          </Note>
        )}
        {notCounted && !summary && <Note kind="warn">The deck could not be counted. {messageOf(notCounted)}</Note>}
      </div>
      <Board onDrop={onDrop} areaName={(area) => SECTION_NAMES[area as Section] ?? area}>
        <div className={beside ? "decks-editor" : undefined}>
          {beside && <section className="decks-side" aria-label="Add cards"><h2>Add cards</h2>{panel}</section>}
          <div className="decks-main">
            <Tabs
              label="About the deck"
              value={tab}
              onChange={setTab}
              tabs={[
                {
                  value: "deck", label: "Deck", content: !arrived ? <Loading lines={8} label="Loading the deck" /> : (
                    <>
                      <About deck={deck} summary={summary} rules={rules} counting={counting} onList={() => setOpen("list")} onNote={() => setOpen("details")} onCount={() => setOpen("count")} />
                      {moving && (
                        <div className="decks-moving" role="status">
                          <span>{moving.picked ? `Now the place for ${nameOf(readStack(moving.picked)!.passcode)}` : "Tap the card you want to move"}</span>
                          <Button small onClick={() => setMoving(undefined)}>Done</Button>
                        </div>
                      )}
                      <CardHint {...hinting}><DeckBoard
                        cards={cards}
                        kinds={summary && <Kinds counts={summary.counts} bar={false} />}
                        look={look}
                        limits={limits}
                        missing={missing}
                        locked={locked}
                        moving={moving}
                        view={view}
                        onView={setView}
                        onOpen={onOpen}
                        onRemove={(id) => setCount(readStack(id)!, 0)}
                        onCount={(id, by) => {
                          const at = readStack(id)!;
                          setCount(at, countOf(at) + by);
                        }}
                        onPlace={(section) => {
                          if (moving?.picked) placeCard(moving.picked, section);
                          setMoving({ picked: undefined });
                        }}
                      /></CardHint>
                      {summary && <Problems legality={summary.legality} why={rules?.why} />}
                    </>
                  ),
                },
                { value: "hand", label: "Test hand", content: <CardHint {...hinting}><TestHandTab main={cards.main} hand={hand?.main === cards.main ? hand.hand : undefined} onHand={(next) => setHand({ main: cards.main, hand: next })} look={look} summary={summary} /></CardHint> },
                { value: "pull", label: "Pull list", content: <PullListTab deck={place} collection={from.collection === ALL_COLLECTIONS ? undefined : from.collection} saving={!settled} /> },
                { value: "stats", label: "Stats", content: <StatsTab summary={summary} /> },
                {
                  value: "suggestions", label: about?.open_suggestions ? `Suggestions ${about.open_suggestions}` : "Suggestions",
                  content: <SuggestionsTab place={place} revision={deck.revision} settled={settled} owned={collection ? ownedIn(library, storage) : undefined} session={session} />,
                },
              ]}
            />
          </div>
        </div>
      </Board>
      {!wide && <Dialog open={open === "adding"} onClose={close} title="Add cards" actions={<Button look="main" onClick={close}>Done</Button>}>{panel}</Dialog>}
      <CardWindow
        card={card}
        count={card ? countOf(card) : 0}
        library={library}
        look={look}
        limits={limits}
        locked={locked}
        counting={counting}
        onCount={(count) => {
          setCount(card!, count);
          if (count === 0) setCard(undefined);
        }}
        onMove={(to) => {
          placeCard(`${card!.section}:${card!.passcode}`, to);
          if (countOf(card!) <= 1) setCard(undefined);
        }}
        onClose={() => setCard(undefined)}
      />
      <TakeBack asking={state.asking} onLeave={session.leaveAsked} onTake={session.takeAsked} />
      {open === "rename" && <RenameDeckDialog deck={place} onClose={close} onRenamed={(to) => void go(deckAddress(to), { replace: true })} />}
      {open === "move" && <MoveDecksDialog decks={[place]} onClose={close} onMoved={(folder) => void go(deckAddress({ folder, filename: place.filename }), { replace: true })} />}
      {open === "details" && (
        <Details
          place={place}
          onClose={close}
          details={{
            cover: about?.chosen_cover_id ?? null, tags: about?.tags ?? [], format: about?.format_label ?? "", notes: about?.notes ?? "",
            covers: stacks([...cards.main, ...cards.extra, ...cards.side], look).map(({ passcode }) => ({ image: passcode, name: nameOf(passcode) })),
          }}
        />
      )}
      {open === "export" && <ExportDialog deck={place} total={total} missing={summary?.owned?.missing} count={from} onClose={close} />}
      {open === "list" && <BanListDialog deck={place} chosen={wanted} onChosen={(next) => choices.chooseList(next || null)} onClose={close} />}
      {open === "save-list" && listChosen && <SaveListDialog list={listChosen} cards={cards} look={look} library={library} onSaved={(name) => { say(`${name} saved. Choose it under “Which ban list”`); }} onClose={close} />}
      {open === "count" && (
        <CountDialog
          library={library}
          cards={cards}
          from={from}
          onStorage={choices.chooseStorage}
          onClose={close}
        />
      )}
    </Page>
  );
}

/** The outline of "undo", the other way round. */
const REDO = "M16 5l4 4-4 4M20 9H10a5 5 0 000 10h3";
const clock = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit" });
const originOf = ({ by, by_key: isKey, source }: LastChange): string => (isKey ? `by ${by}${source === "mcp" ? ", an assistant" : ", an API key"}` : by ? "in another window or on another device" : "It is not known where.");

/** The last change is not from this browser: Undo first says what it would take back. */
function TakeBack({ asking, onLeave, onTake }: { asking: { change: LastChange; text: string } | undefined; onLeave: () => void; onTake: () => void }) {
  const [shown, setShown] = useState(asking); // stays while the window closes
  if (asking && asking !== shown) setShown(asking);
  const { change, text } = asking ?? shown ?? {};
  return (
    <Dialog
      open={asking !== undefined}
      onClose={onLeave}
      title="Take back this change?"
      actions={<><Button look="quiet" onClick={onLeave}>Leave</Button><Button look="main" onClick={onTake}>Take back</Button></>}
    >
      {change && (
        <>
          <p><b>{text}</b></p>
          <p className="small">{changedDay(change.at)}, {clock.format(new Date(change.at * 1000))}, {originOf(change)}</p>
        </>
      )}
    </Dialog>
  );
}

/** Knows the tags of the other decks, to offer them. */
function Details(props: { place: Place; details: Parameters<typeof DetailsDialog>[0]["details"]; onClose: () => void }) {
  const { data } = useQuery(decksQuery({ collection: undefined, storage: undefined }, undefined));
  return <DetailsDialog deck={props.place} details={props.details} known={allTags(data ?? [])} onClose={props.onClose} />;
}

/** Copies of a card where they are counted. Known at once, before the server has counted. */
function ownedIn(library: Library, storage: CountFrom["storage"]): (id: number) => number {
  const { quantity, storage: places } = library.stacks;
  const wanted = storage === undefined ? undefined : storage === NO_STORAGE ? -1 : library.storages.findIndex(({ name }) => name === storage);
  return (id) => {
    const card = library.cardOf.get(id);
    if (card === undefined) return 0;
    return stacksOfCard(library, card).reduce((sum, stack) => sum + (wanted === undefined || places[stack] === wanted ? quantity[stack]! : 0), 0);
  };
}

function About({ deck, summary, rules, counting, onList, onNote, onCount }: { deck: Deck; summary: Summary | undefined; rules: ReturnType<typeof verdict> | undefined; counting: boolean; onList: () => void; onNote: () => void; onCount: () => void }) {
  const notes = deck.metadata?.notes;
  const [open, setOpen] = useState(false); // on a phone; elsewhere everything is there
  if (!summary || !rules) return <div className="decks-about"><Loading lines={3} label="Counting the deck" /></div>;
  const { archetypes, main_archetype: main, automatic_text: automatic, owned, legality } = summary;
  const cost = missingCost(summary);
  const { genesys, problems } = legality;
  return (
    <div className={open ? "decks-about decks-about--open" : "decks-about"}>
      <button type="button" className="decks-brief" aria-expanded={open} onClick={() => setOpen(!open)}>
        <span>
          <b>{rules.list}</b> {!open && <span className={`decks-deck-verdict--${rules.kind}`}>{rules.text}</span>}
          {genesys && `, ${genesys.points}${genesys.limit === null ? "" : ` of ${genesys.limit}`} points`}
        </span>
        <span>
          {owned && <><b>{owned.owned}</b> of {owned.needed} yours{owned.missing > 0 && `, ${owned.missing} missing${cost ? `, ${cost}` : ""}`}</>}
          {!owned && worth(summary) && `Worth ${worth(summary)}`}
        </span>
        <Icon name={open ? "up" : "down"} />
      </button>
      <div>
        <b>{main ? archetypes.slice(0, 2).map(({ name, copies: number }) => `${name} ${number}`).join(", ") : summary.counts.main > 0 ? "No main archetype" : "Empty"}</b>
        <Kinds counts={summary.counts} />
        <p>{notes ? <><b>Your note:</b> {notes} </> : null}<button type="button" className="decks-text-button" onClick={onNote}>{notes ? "Edit" : "Add a note"}</button></p>
        {automatic && <p className="decks-automatic">{automatic} <span className="decks-deck-auto" data-tip="Counted from the cards">automatic</span></p>}
      </div>
      <dl className="decks-facts">
        <dt>Rules</dt><dd>{rules.list} <button type="button" className="decks-text-button" onClick={onList}>Change<span className="sr"> the ban list</span></button></dd>
        <dt>Allowed</dt><dd className={`decks-deck-verdict--${rules.kind}`}>{rules.kind === "good" ? "Yes" : problems.length > 0 ? <>No <button type="button" className="decks-text-button" onClick={showProblems}>Why</button></> : rules.text}</dd>
        {genesys && <><dt>Points</dt><dd className={genesys.limit !== null && genesys.points > genesys.limit ? "decks-over" : undefined}>{genesys.points}{genesys.limit !== null && ` of ${genesys.limit}`}</dd></>}
        <dt>Yours</dt><dd>{owned ? `${owned.owned} of ${owned.needed}` : counting ? "-" : "not counted"} <button type="button" className="decks-text-button" onClick={onCount}>Change<span className="sr"> where cards are counted</span></button></dd>
        {owned && <><dt>Missing</dt><dd>{owned.missing === 0 ? "None" : <>{owned.missing} {owned.missing === 1 ? "card" : "cards"}{cost && `, ${cost}`}</>}</dd></>}
        {worth(summary) && <><dt>Worth</dt><dd>{worth(summary)}</dd></>}
        {deck.metadata && <><dt>Changed</dt><dd>{changedDay(deck.metadata.updated_at)}</dd></>}
      </dl>
    </div>
  );
}

const PROBLEMS = "deck-problems";
const showProblems = () => {
  const list = document.querySelector<HTMLElement>(`#${PROBLEMS}`);
  list?.scrollIntoView({ block: "center" });
  list?.focus({ preventScroll: true });
};

/** Below the cards: it changes with every copy that is taken out or put in, and must not push them under the pointer. */
function Problems({ legality: { problems }, why }: { legality: Summary["legality"]; why: string | undefined }) {
  if (problems.length === 0 && !why) return null;
  return (
    <div className="decks-problems" id={PROBLEMS} tabIndex={-1}>
      {why && <p>{why}</p>}
      {problems.length > 0 && <ul aria-label="Problems">{problems.slice(0, 12).map((problem) => <li key={problemText(problem)}><Icon name="warning" />{problemText(problem)}</li>)}</ul>}
    </div>
  );
}
