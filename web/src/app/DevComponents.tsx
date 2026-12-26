import "./DevComponents.css";

import { type ReactNode, useMemo, useState } from "react";

/* oxlint-disable no-restricted-imports -- only here, to try the windows out before a page places them */
/* oxlint-enable no-restricted-imports */
import { api, take } from "../api/client";
import type { components } from "../api/schema";
import { messageOf } from "../api/errors";
import type { Job } from "../data/jobs";
import { cardAddress, cardPicture } from "../data/addresses";
import { type CopySummary, copyWords, stacksOfCard, stacksOfPrinting, summarise } from "../data/copies";
import { type CopyTraits, entryOf, groupOf, idOfPrinting, type Library, rarityName, traitsOf } from "../data/library";
import { useChange } from "../data/change";
import { takeChange, useCollectionChange } from "../data/collectionChange";
import { dayNumber, dayOf, type PriceValue, today } from "../data/money";
import { useOpenLibrary } from "../data/openLibrary";
import { evaluate, rowPrice, sortBy, type View } from "../data/query/evaluate";
import { EMPTY_FILTER } from "../data/query/filter";
import { knownCodes } from "../data/setCodes";
import { Button, ButtonLink, IconButton } from "../ui/Button";
import { CardTile, Wall } from "../ui/CardTile";
import { PriceChart } from "../ui/chart/PriceChart";
import { SAMPLE_TODAY, SAMPLES } from "../ui/chart/samples";
import { Chip, Chips, FilterChip } from "../ui/Chip";
import { Combobox } from "../ui/Combobox";
import { Dialog } from "../ui/Dialog";
import { CopyMarks, MarkLegend, StoragePlace } from "../ui/CopyMarks";
import { Board, BoardArea, BoardCard } from "../ui/dnd/Board";
import { SortableList } from "../ui/dnd/Sortable";
import { AmountField, CheckBox, DateField, PasswordField, RadioList, SearchInput, Select, SetCodeField, Switch, TextArea, TextField } from "../ui/Field";
import { Figures } from "../ui/Figures";
import { FileDrop } from "../ui/FileDrop";
import { Fold } from "../ui/Fold";
import { Icon } from "../ui/Icon";
import { LargePicture } from "../ui/LargePicture";
import { JobStatus } from "../ui/JobStatus";
import { Bone, Loading, LoadingRows, LoadingWall } from "../ui/Loading";
import { MenuAt, MenuButton, type MenuEntry } from "../ui/Menu";
import { Note } from "../ui/Note";
import { NotSavedNote } from "../ui/NotSavedNote";
import { Empty, Page } from "../ui/Page";
import { Pager } from "../ui/Pager";
import { Price, PriceTotal } from "../ui/Price";
import { Progress } from "../ui/Progress";
import { type Range, RangeField } from "../ui/RangeField";
import { RarityStamp } from "../ui/Rarity";
import { List, Row, Thumb } from "../ui/Row";
import { say } from "../ui/say";
import { Segmented } from "../ui/Segmented";
import { SelectionBar } from "../ui/SelectionBar";
import { Stepper } from "../ui/Stepper";
import { type Column, type Sort, Table } from "../ui/Table";
import { useAddress } from "../ui/useAddress";
import { fieldsReady, useField } from "../ui/useField";
import { useAmount, useDay, useSetCode } from "../ui/useReadField";
import { Tabs } from "../ui/Tabs";
import { VirtualList, VirtualWall } from "../ui/Virtual";

type Schemas = components["schemas"];

const LONG_NAME = "Magicians' Souls of the Forgotten Sky Temple Archfiend-Synchro-Fusion-Pendulum-Dragon Summoned by the Unbreakable Spirit";
const picture = (number: number) => `/media/cards/${1000 + number}`;
const RARITIES = [["Common", "C"], ["Rare", "R"], ["Super Rare", "SR"], ["Ultra Rare", "UR"], ["Quarter Century Secret Rare", "QCScR", "Quarter Century"]].map(([label, short, badge]) => ({ label: label!, short: short!, badge: badge ?? short!, tiny: short!, known: true }));
const eur = (amount: number, state: PriceValue["state"] = "normal", date?: string): PriceValue => ({ amount, currency: "EUR", state, date: date ?? null });
const PRICES: [string, PriceValue | undefined][] = [
  ["Normal", eur(12.4)], ["Sources differ", eur(12.4, "medium")], ["Uncertain", eur(12.4, "low")], ["Cheapest offer", eur(12.4, "offer_only")], ["Of the card", eur(12.4, "card")],
  ["Converted", eur(12.4, "converted")], ["Several prices", { ...eur(12.4), from: true }], ["None", eur(0, "none")], ["Old", eur(12.4, "normal", dayOf(dayNumber(today()) - 9))], ["Loading", undefined],
];

const UNUSUAL: CopyTraits = { language: { id: "DE", label: "German" }, condition: { id: "Played", label: "Played", short: "PL" }, firstEdition: true, storage: "Blue Binder", position: "Page 3" };
const SEVERAL: CopySummary = {
  copies: 3,
  languages: [{ id: "EN", label: "English" }, { id: "DE", label: "German" }, { id: "JP", label: "Japanese" }],
  marks: [{ kind: "Good", sign: "GD", name: "Good", copies: 1, all: false }, { kind: "edition", sign: "1st", name: "1st edition", copies: 3, all: true }],
  words: ["English, Good, 1st edition", "German, Near Mint, 1st edition", "Japanese, Near Mint, 1st edition"],
};

/**
 * Every part of src/ui once, with invented content, for builders and for the browser tests. Not in the release
 * build. `?part=charts` shows one group alone.
 */
const JOB: Job = { id: "demo", kind: "demo", title: "Fetching card pictures", state: "running", done: 1200, total: 4000, counts: { downloaded: 1200 }, can_cancel: true, ended_at: "2026-01-02T10:00:00+00:00" };

export function Component() {
  const [params] = useAddress();
  const wanted = params.get("part");
  return (
    <Page title="Components" intro="Everything in src/ui. Copy from here." actions={<Button look="main">Main action</Button>}>
      <Chips label="Groups">{Object.keys(GROUPS).map((name) => <ButtonLink key={name} small to={`/dev/components?part=${name}`}>{name}</ButtonLink>)}</Chips>
      {Object.entries(GROUPS).map(([name, Group]) => (!wanted || wanted === name) && <Group key={name} />)}
    </Page>
  );
}

const GROUPS = { basics: Basics, fields: Fields, windows: Windows, cards: Cards, rows: Rows, choices: Choices, long: LongLists, library: LibraryWall, charts: Charts, saving: Saving };

/** The pattern for every form that changes something. */
function Saving() {
  const [name, setName] = useState("");
  const create = useChange({
    send: (body: { name: string }, once) => take(api.POST("/api/v1/collections", { body, headers: once })),
    refreshes: ["collections"],
    onSaved: (_, { name: made }) => {
      say(`${made} created`);
      setName("");
    },
  });
  return (
    <Section title="A change that can fail">
      <form className="dev-form" onSubmit={(event) => { event.preventDefault(); create.run({ name }); }}>
        <TextField label="Name of the collection" value={name} onChange={(event) => setName(event.target.value)} />
        <NotSavedNote change={create} />
        <Button look="main" type="submit" busy={create.busy}>Create</Button>
      </form>
    </Section>
  );
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="dev-section" aria-label={title}>
      <h2>{title}</h2>
      {children}
    </section>
  );
}

function Basics() {
  return (
    <>
      <Section title="Buttons">
        <Button>Normal</Button>
        <Button look="main">Main</Button>
        <Button look="quiet">Quiet</Button>
        <Button look="danger">Delete</Button>
        <Button look="confirm">Delete now</Button>
        <Button small>Small</Button>
        <Button disabled>Disabled</Button>
        <Button busy>Saving</Button>
        <Button small busy>Save copy</Button>
        <Button busy><Icon name="file" />Import</Button>
        <ButtonLink to="/">Link</ButtonLink>
        <IconButton icon="edit" label="Edit" />
      </Section>
      <Section title="Notes">
        <Note>Plain information.</Note>
        <Note kind="good">Everything was saved.</Note>
        <Note kind="warn" action={<Button small>Try again</Button>}>One source did not answer.</Note>
        <Note kind="bad">The file could not be read.</Note>
      </Section>
      <Section title="Loading, progress and empty">
        <Loading lines={3} />
        <LoadingWall count={4} />
        <LoadingRows count={2} />
        <Bone className="input" />
        <Progress label="Demo Set 10" done={34} total={100} />
        <Progress label="Reading the file" done={0} total={undefined} text="Starting" />
        <JobStatus job={{ ...JOB, state: "running", step: "Card list DE" }} />
        <JobStatus job={{ ...JOB, state: "done" }} results={({ downloaded }) => [`${downloaded} pictures`]} />
        <JobStatus job={{ ...JOB, state: "failed", error: "The disk is full" }} />
        {/* The four kinds: nothing yet, nothing matches, all done, failed. */}
        <Empty icon="cards" title="No cards yet" action={<Button look="main">Add cards</Button>}>Scan them, import a list or add them by hand.</Empty>
        <Empty icon="search" title="No card matches" action={<Button look="main">Clear filters</Button>} />
        <Empty icon="check" title="Nothing to review" action={<Button look="main">Scan more</Button>} />
        <Empty icon="warning" title="Your cards could not be loaded" action={<Button look="main">Try again</Button>}>Nothing is lost.</Empty>
        <Fold title="Details">Only shown when wanted.</Fold>
      </Section>
      <Section title="A form that is checked">
        <CheckedForm />
      </Section>
      <Section title={`Long names: ${LONG_NAME}`}>
        <TextField label={LONG_NAME} hint={LONG_NAME} error={LONG_NAME} defaultValue={LONG_NAME} />
        <Select label="Card" defaultValue={LONG_NAME}><option>{LONG_NAME}</option></Select>
        <CheckBox label={LONG_NAME} />
        <Switch label={LONG_NAME} defaultChecked />
        <Note kind="warn" action={<Button small>{LONG_NAME}</Button>}>{LONG_NAME}</Note>
        <Button>{LONG_NAME}</Button>
      </Section>
    </>
  );
}

const KNOWN = knownCodes(["DS10-EN001", "DS10-DE001", "DS10-EN002", "LOB-EN001"], { EN: "EN", DE: "DE" });

function Fields() {
  const [on, setOn] = useState(true);
  const [search, setSearch] = useState("lantern");
  const amount = useAmount({ start: 350 });
  const dollars = useAmount({ currency: "$", optional: true });
  const day = useDay({ past: true, optional: true });
  const code = useSetCode({ known: KNOWN, optional: true });
  const [files, setFiles] = useState<string[]>([]);
  const [set, setSet] = useState<string | null>(null);
  const [level, setLevel] = useState<Range>({ from: 4, to: null });
  const [copies, setCopies] = useState(3);
  return (
    <>
      <Section title="Fields">
        <TextField label="Name" hint="As printed on the card" defaultValue="Azure Dragon" />
        <TextField label="Pages" error="Enter a number from 1 to 100." defaultValue="0" inputMode="numeric" />
        <PasswordField label="New password" autoComplete="new-password" />
        <Select label="Condition" defaultValue="Near Mint"><option>Mint</option><option>Near Mint</option><option>Played</option></Select>
        <AmountField label="Price paid" {...amount.props} />
        <AmountField label="Price in dollars" {...dollars.props} />
        <DateField label="Bought on" {...day.props} />
        <SetCodeField label="Set code" {...code.props} />
        <TextArea label="Notes" />
        <SearchInput label="Find in this list" value={search} onChange={setSearch} />
        <CheckBox label="First edition" defaultChecked />
        <CheckBox label="Not available" disabled />
        <Switch label="Update prices every day" checked={on} onChange={(event) => setOn(event.target.checked)} />
      </Section>
      <Section title="Choosing from many">
        <Combobox label="Set" value={set} onChange={setSet} options={SETS} placeholder="Any set" />
        <p data-testid="set">Chosen: {set ?? "any"}</p>
        <RangeField label="Level or rank" min={0} max={13} value={level} onChange={setLevel} />
        <p data-testid="level">Level {level.from ?? "any"} to {level.to ?? "any"}</p>
        <Stepper label="Copies" value={copies} max={99} onChange={setCopies} />
        <p data-testid="copies">{copies} copies</p>
      </Section>
      <Section title="Files">
        <FileDrop label="Choose a file or drop it here" hint="CSV or JSON" accept=".csv,.json" onFiles={(chosen) => setFiles(chosen.map((file) => file.name))} />
        <p data-testid="files">{files.join(", ") || "No file"}</p>
      </Section>
    </>
  );
}

const SETS = Array.from({ length: 1200 }, (_, index) => ({ value: `S${index}`, label: `Demo Set ${index}`, detail: `S${index}` }));

function Windows() {
  const [open, setOpen] = useState<"form" | "list" | "gone">();
  const [there, setThere] = useState(true);
  const [done, setDone] = useState("Nothing yet");
  const [count, setCount] = useState(3);
  const [held, setHeld] = useState<HTMLElement | null>(null);
  const entries: MenuEntry[] = [
    { label: "Move to another storage", icon: "cards", onSelect: () => setOpen("form") },
    { label: "Edit", icon: "edit", onSelect: () => setDone("Edit") },
    { label: "Open Cards", icon: "cards", to: "/cards" },
    { label: "Sell", hint: "Nothing left to sell", disabled: true, onSelect: () => setDone("Sell") },
    "line",
    { label: "Delete", icon: "close", danger: true, onSelect: () => setDone("Delete") },
  ];
  const close = () => setOpen(undefined);
  return (
    <>
      <Section title="Menus and windows">
        <MenuButton label="More actions" entries={entries} />
        <MenuButton label="Sort" entries={entries}>Sort</MenuButton>
        <Button onClick={() => setOpen("form")}>Move cards</Button>
        <Button onClick={() => setOpen("list")}>Long window</Button>
        {there && <Button onClick={() => setOpen("gone")}>Delete this button</Button>}
        <p data-testid="done">{done}</p>
        <ul className="wall"><CardTile name="Hold me" to="/cards" picture={picture(1)} showPrice={false} onHold={setHeld} /></ul>
        <MenuAt anchor={held} label="Hold me" entries={entries} onClose={() => setHeld(null)} />
      </Section>
      <Section title="Short messages">
        <Button onClick={() => { setCount(count - 1); say("1 copy removed", { undo: () => { setCount(count); say("1 copy is back"); } }); }}>Remove one</Button>
        <Button onClick={() => say("The card could not be saved. Try again.", { bad: true })}>Fail</Button>
        <Button onClick={() => say(`${LONG_NAME} could not be moved to ${LONG_NAME}. It lies where it was before. Look at the storage, then try again.`, { bad: true })}>Fail at length</Button>
        <p data-testid="count">{count} copies</p>
      </Section>
      <Dialog open={open === "form"} onClose={close} title="Move 3 cards" actions={<><Button onClick={close}>Cancel</Button><Button look="main" onClick={() => { close(); say("3 cards moved"); }}>Move</Button></>}>
        <TextField label="Storage" defaultValue="Blue Binder" />
        <Select label="Page"><option>1</option><option>2</option></Select>
        <Button onClick={() => say("The storage is full.", { bad: true })}>Check</Button>
      </Dialog>
      <Dialog open={open === "list"} onClose={close} title={LONG_NAME} wide>
        <List>{Array.from({ length: 40 }, (_, index) => <Row key={index} title={`Card ${index + 1}`} detail="DS10-EN001" figure="1" />)}</List>
      </Dialog>
      <Dialog open={open === "gone"} onClose={close} title="Delete the button?" actions={<Button look="confirm" onClick={() => { setThere(false); close(); }}>Delete now</Button>}>
        <p>The button that opened this window is gone afterwards.</p>
      </Dialog>
    </>
  );
}

function Cards() {
  const [ticked, setTicked] = useState<number[]>([2]);
  const tick = (number: number) => ({ checked: ticked.includes(number), onChange: (on: boolean) => setTicked(on ? [...ticked, number] : ticked.filter((other) => other !== number)) });
  return (
    <>
      <Section title="Card tiles">
        <LargePicture>
        <Wall label="Cards">
          <CardTile name="Azure Dragon" to="/cards/1001" picture={picture(1)} count={3} rarity={RARITIES[3]} price={{ ...eur(12345), from: true }} code="DS10-EN001" />
          <CardTile name={LONG_NAME} to="/cards/1002" picture={picture(2)} count={1} rarity={RARITIES[4]} price={eur(12345, "low")} code="DS10-EN002" copies={SEVERAL} />
          <CardTile name="Without a picture" to="/cards/1003" picture={undefined} count={12} rarity={RARITIES[0]} price={eur(0.02, "medium")} code="DS10-EN003" />
          <CardTile name="Picture that fails" to="/cards/1004" picture="/media/cards/999999" rarity={RARITIES[1]} price={eur(3, "offer_only")} />
          <CardTile name="Not owned" to="/cards/1005" picture={picture(5)} count={0} rarity={RARITIES[2]} price={eur(0, "none")} />
          <CardTile name="Price on its way" to="/cards/1006" picture={picture(6)} count={2} rarity={RARITIES[2]} price={undefined} />
        </Wall>
        </LargePicture>
      </Section>
      <Section title="Selecting">
        <Wall label="Cards to select">
          {[1, 2, 3].map((number) => <CardTile key={number} name={`Card ${number}`} to="/cards" picture={picture(number)} showPrice={false} select={tick(number)} />)}
        </Wall>
        <SelectionBar count={ticked.length} onClear={() => setTicked([])}><Button>Move</Button></SelectionBar>
      </Section>
      <Section title="Prices">
        <List label="Prices">{PRICES.map(([name, price]) => <Row key={name} title={name} figure={<Price price={price} />} />)}</List>
        <PriceTotal total={{ amount: 1240.5, currency: "EUR", uncertain: 80, copiesWithoutPrice: 3, general: 12, copiesGeneral: 2 }} />
      </Section>
      <Section title="Rarities">
        <Chips label="Rarities">{RARITIES.map((rarity) => <RarityStamp key={rarity.label} rarity={rarity} />)}</Chips>
        <p>{RARITIES.map(rarityName).join(", ")}</p>
        <p><CopyMarks traits={UNUSUAL} scans={{ count: 2, poor: true }} /> <StoragePlace traits={UNUSUAL} /></p>
      </Section>
    </>
  );
}

const ORDER = ["Main deck", "Extra deck", "Side deck", "Notes"].map((name) => ({ id: name, name }));
interface Line { id: number; name: string; copies: number }
const LINES: Line[] = [["Azure Dragon", 3], ["Ember Knight", 1], ["Hollow Wizard", 7]].map(([name, copies], id) => ({ id, name: String(name), copies: Number(copies) }));
const COLUMNS: Column<Line, "name" | "copies">[] = [
  { key: "name", label: "Name", cell: (line) => <b>{line.name}</b> },
  { key: "copies", label: "Copies", number: true, cell: (line) => line.copies },
];

function Rows() {
  const [ticked, setTicked] = useState(false);
  const [order, setOrder] = useState(ORDER);
  const [sort, setSort] = useState<Sort<"name" | "copies">>({ key: "name", down: false });
  const sorted = LINES.toSorted((a, b) => (sort.key === "name" ? a.name.localeCompare(b.name) : a.copies - b.copies) * (sort.down ? -1 : 1));
  return (
    <>
      <Section title="Rows">
        <List label="Rows">
          <Row title="Azure Dragon" detail="DS10-EN001 · Near Mint" before={<Thumb picture={picture(1)} />} figure="€12.40" to="/cards/1001" actions={<MenuButton label="More for Azure Dragon" entries={[{ label: "Edit", onSelect: () => undefined }]} />} />
          <Row title={LONG_NAME} detail={LONG_NAME} before={<Thumb />} figure="€12,345.00" to="/cards/1002" />
          <Row title="With a tick box" select={{ name: "With a tick box", checked: ticked, onChange: setTicked }} figure={<Stepper label="Copies" value={2} onChange={() => undefined} />} />
          <Row title="Will be removed" figure="2" state="marked" />
          <Row title="Just came in" figure="1" state="new" />
        </List>
      </Section>
      <Section title="Own order">
        <SortableList label="Own order" items={order} render={(item) => <span className="txt"><b>{item.name}</b></span>} onMove={setOrder} />
        <p data-testid="order">{order.map((item) => item.name).join(", ")}</p>
      </Section>
      <Section title="Cards to drag between areas">
        <BoardSample />
      </Section>
      <Section title="Table, from 900 px">
        <Table
          label="Copies"
          columns={COLUMNS}
          items={sorted}
          keyOf={(line) => line.id}
          sort={sort}
          onSort={setSort}
        />
      </Section>
    </>
  );
}

function Choices() {
  const [view, setView] = useState<"cards" | "rows" | "table">("cards");
  const [tab, setTab] = useState<"one" | "two" | "three">("one");
  const [foil, setFoil] = useState(false);
  const [rarity, setRarity] = useState<string>();
  const [page, setPage] = useState(3);
  const [language, setLanguage] = useState<"en" | "de">("en");
  return (
    <Section title="Choices">
      <Segmented label="View" value={view} onChange={setView} options={[{ value: "cards", label: "Cards" }, { value: "rows", label: "Rows" }, { value: "table", label: "Table", disabled: true }]} />
      <Segmented label="Long words" value="a" onChange={() => undefined} options={[{ value: "a", label: "Everything in the collection" }, { value: "b", label: "Only what is for sale" }, { value: "c", label: "Only what is missing" }]} />
      <Chips label="Filters">
        <Chip on={foil} onChange={setFoil}>First edition</Chip>
        <FilterChip label="Rarity" value={rarity} onOpen={() => setRarity("Quarter Century Secret Rare")} onClear={() => setRarity(undefined)} />
      </Chips>
      <RadioList label="Language" value={language} onChange={setLanguage} options={[{ value: "en", label: "English" }, { value: "de", label: "German" }]} />
      <Tabs label="Card" value={tab} onChange={setTab} tabs={[{ value: "one", label: "Your copies", content: "Three copies" }, { value: "two", label: "All printings", content: "Nine printings" }, { value: "three", label: "Rulings and text", content: "The text" }]} />
      <Pager label="Pages of the binder" page={page} pages={24} onChange={setPage} />
    </Section>
  );
}

function LongLists() {
  const [look, setLook] = useState<"rows" | "cards">("rows");
  return (
    <Section title="Long lists">
      <Fold title="Opens above the list"><div className="dev-tall">700 px</div></Fold>
      <Segmented label="List" value={look} onChange={setLook} options={[{ value: "rows", label: "2,000 rows" }, { value: "cards", label: "2,000 cards" }]} />
      {look === "rows"
        ? <VirtualList id="dev-rows" label="Rows" count={2000} render={(index) => <Row key={index} title={index % 7 ? `Row ${index + 1}` : `Row ${index + 1}: ${LONG_NAME}`} detail="DS10-EN001" to="/cards" />} />
        : <VirtualWall id="dev-cards" label="Cards" count={2000} render={(index) => <CardTile key={index} name={`Card ${index + 1}`} to="/cards" picture={picture((index % 12) + 1)} price={eur(index / 10)} />} />}
    </Section>
  );
}

/** The real way from the server to the list: catalog, prices and collection joined, sorted and drawn. */
function LibraryWall() {
  const { library, error, pricesError, open: { file: filename = null } } = useOpenLibrary();
  const [view, setView] = useState<View>("cards");
  const result = useMemo(() => library && evaluate(library, { filter: EMPTY_FILTER, sort: sortBy("name"), view }), [library, view]);
  const add = useCollectionChange({
    send: (body: Schemas["CardAddRequest"], once) =>
      takeChange(take(api.POST("/api/v1/collections/{filename}/cards", { params: { path: { filename: filename! }, query: { response: "summary" } }, headers: once, body }))),
  });
  if (error) return <Note kind="bad">{messageOf(error)}</Note>;
  if (!library || !result) return <Loading lines={6} label="Loading the cards" />;
  const { cards, printings, rarities } = library;
  const { card, printing, stack, copies, totals } = result;
  const first = groupOf(library.printingsOfCard, card[0]!)[0]!;
  const copy = { card_id: cards.id[card[0]!]!, set_code: printings.code[first]!, exact_code: true, not_in_catalog: false, rarity: rarities[printings.rarity[first]!]!.label, quantity: 1, language: "EN", condition: "Near Mint", first_edition: false };
  return (
    <Section title="Cards of the server">
      <Figures totals={totals} />
      {pricesError && <Note kind="warn">{messageOf(pricesError)}</Note>}
      <Fold title="What the marks mean"><MarkLegend vocabulary={library.vocabulary} /></Fold>
      <Segmented label="A row is" value={view} onChange={setView} options={[{ value: "cards", label: "A card" }, { value: "printings", label: "A printing" }, { value: "stacks", label: "Equal copies" }]} />
      <Button busy={add.busy} onClick={() => add.run(copy)}>Add a copy of the first card</Button>
      <NotSavedNote change={add} />
      {view === "stacks"
        ? (
          <VirtualList
            id="dev-stacks"
            label="Library"
            count={totals.rows}
            render={(row) => (
              <Row
                key={rowName(library, card[row]!, printing[row]!, stack[row]!)}
                title={cards.name[card[row]!]!}
                detail={<>{printings.code[printing[row]!]} {stack[row]! >= 0 && <><CopyMarks traits={traitsOf(library, stack[row]!)} /> <StoragePlace traits={traitsOf(library, stack[row]!)} /></>}</>}
                tip={stack[row]! >= 0 ? copyWords(traitsOf(library, stack[row]!)) : undefined}
                before={copies[row]}
                figure={<Price price={rowPrice(library, result, row)} />}
                to={cardAddress(cards.id[card[row]!]!)}
              />
            )}
          />
        ) : (
          <VirtualWall
            id="dev-library"
            label="Library"
            count={totals.rows}
            render={(row) => (
              <CardTile
                key={view === "cards" ? cards.id[card[row]!] : rowName(library, card[row]!, printing[row]!)}
                name={cards.name[card[row]!]!}
                to={cardAddress(cards.id[card[row]!]!)}
                picture={cardPicture(cards.images[card[row]!]![0]!)}
                count={copies[row]!}
                price={rowPrice(library, result, row)}
                scans={{ count: row % 3, poor: row % 3 === 2 }}
                copies={summarise(library, view === "cards" ? stacksOfCard(library, card[row]!) : stacksOfPrinting(library, printing[row]!))}
                {...(view === "printings" && { code: printings.code[printing[row]!], rarity: rarities[printings.rarity[printing[row]!]!] })}
              />
            )}
          />
        )}
    </Section>
  );
}

/** Keys are names: after a change the same position can be another row. */
function rowName(library: Library, card: number, printing: number, stack = -1): string {
  const copies = stack < 0 ? "" : JSON.stringify({ ...entryOf(library, stack), expected_quantity: undefined });
  return `${library.cards.id[card]} ${printing < 0 ? "" : idOfPrinting(library, printing)} ${copies}`;
}

function Charts() {
  return SAMPLES.map(({ title, history }) => (
    <Section key={title} title={title}>
      <PriceChart history={history} name="Azure Dragon" label={`DS10-EN001 · Ultra Rare · ${title}`} today={SAMPLE_TODAY} why="Only one of the sources lists this printing." onEnterPrice={() => say("Enter a price")} />
    </Section>
  ));
}

/** Fields are checked when they are left. Save is never grey: it marks what is missing and goes there. */
function CheckedForm() {
  const name = useField("", (text) => (text.trim() ? undefined : "Enter a name"));
  const price = useAmount();
  return (
    <form
      noValidate
      onSubmit={(event) => {
        event.preventDefault();
        if (fieldsReady(event.currentTarget, [name, price])) say(`${name.value} saved`);
      }}
    >
      <TextField label="Name of the box" {...name.props} />
      <AmountField label="Paid" {...price.props} />
      <Button type="submit" look="main">Save the box</Button>
    </form>
  );
}

function BoardSample() {
  const [areas, setAreas] = useState<Record<string, string[]>>({ Left: ["Amber", "Azure"], Right: ["Crimson"] });
  return (
    <Board
      areaName={(area) => area}
      onDrop={(card, to) => {
        if (!to) return;
        const without = Object.fromEntries(Object.entries(areas).map(([area, cards]) => [area, cards.filter((other) => other !== card)]));
        const cards = without[to.area]!;
        const at = to.before === undefined ? cards.length : cards.indexOf(to.before);
        setAreas({ ...without, [to.area]: cards.toSpliced(at < 0 ? cards.length : at, 0, card) });
      }}
    >
      {Object.entries(areas).map(([area, cards]) => (
        <BoardArea key={area} area={area} className="list" aria-label={`${area} area`}>
          {cards.map((card) => (
            <BoardCard key={card} id={card} area={area} name={card} picture={<span className="chip">{card}</span>}>
              {(lift) => <button type="button" className="chip" {...lift}>{card}</button>}
            </BoardCard>
          ))}
        </BoardArea>
      ))}
    </Board>
  );
}
