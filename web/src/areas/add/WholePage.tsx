import "./add.css";

import { useQuery } from "@tanstack/react-query";
import { type FormEvent, useMemo, useState } from "react";

import { messageOf } from "../../api/errors";
import { useChoice } from "../../data/choice";
import { type Batch, useBatches } from "../../data/batches";
import { keyOf } from "../../data/collectionChange";
import { lastChangesQuery } from "../../data/history";
import { useUndoEntry } from "../../data/lastUndo";
import { entryOf, type Library } from "../../data/library";
import { copiesIn } from "../../data/move";
import { collectionName, useFormCollection } from "../../data/openCollection";
import { fileNow } from "../../data/renames";
import { useOpenLibrary } from "../../data/openLibrary";
import { evaluate, SORT_LABELS } from "../../data/query/evaluate";
import { activeFilters, type Filter } from "../../data/query/filter";
import { overviewQuery } from "../../data/rowPicture";
import { useAddressFilter } from "../../data/useAddressFilter";
import { Button, ButtonLink } from "../../ui/Button";
import { Chips } from "../../ui/Chip";
import { SearchInput, Select } from "../../ui/Field";
import { counted } from "../../ui/Figures";
import type { ListFilter } from "../../ui/filters/FilterDialog";
import { useFilters } from "../../ui/filters/useFilters";
import { Icon } from "../../ui/Icon";
import { Loading } from "../../ui/Loading";
import { MenuButton } from "../../ui/Menu";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Empty, Page } from "../../ui/Page";
import { PartsSaved } from "../../ui/PartsSaved";
import { RightClick } from "../../ui/RightClick";
import { say } from "../../ui/say";
import { fieldsReady } from "../../ui/useField";
import { useMedia } from "../../ui/useMedia";
import { VirtualList } from "../../ui/Virtual";
import { CardSummaries } from "../../ui/summary/CardSummaries";
import { type Changes, changeOperations, changeWords } from "./copies";
import { useGuard } from "./Guard";
import { takeFrom, useLines } from "./lines";
import { StackLine } from "./StackLine";
import { useSort } from "./useSort";

const FIXED: Partial<Filter> = { owned: "owned" };
const CHIPS: ListFilter[] = ["sets", "storages"];
const FEW = 6;

/** The whole collection line by line, to find many copies and change or remove them together. */
export function Component() {
  const { library, error, retry, open, isOld } = useOpenLibrary();
  const question = useAddressFilter(FIXED);
  const { typed, search, filter, setFilter, clear, serverHits } = question;
  const { sort, entries: sorts } = useSort(question, "name", "add_collection.sort");
  const [all, setAll] = useState(false);
  const lines = useLines();
  const [hadCards, setHadCards] = useState(false);
  const beside = useMedia("(min-width: 1100px)");
  const undo = useUndoEntry();
  const overview = useQuery(overviewQuery).data;
  const file = open.file ?? "";
  // The form begins anew with another collection, not when this one gets another name.
  const [begun, setBegun] = useState(file);
  if (begun !== file && fileNow(begun) !== file) setBegun(file);
  const lastChanges = useQuery({ ...lastChangesQuery(file), enabled: file !== "" && sort.key === "changed" }).data;
  const result = useMemo(() => library && evaluate(library, { filter, sort, view: "stacks", serverHits, lastChanges }), [library, filter, sort, serverHits, lastChanges]);
  const filters = useFilters({ library, filter, onChange: setFilter, own: CHIPS, rows: result ? counted(result.totals.copies, "copy") : "" });
  const title = "Whole collection";

  if (error) {
    return (
      <Page title={title}>
        <Empty icon="warning" title="Your cards could not be loaded" action={<Button look="main" onClick={retry}>Try again</Button>}>Nothing is lost. {messageOf(error)}</Empty>
      </Page>
    );
  }
  if (!library || !result) return <Page title={title}><Loading lines={8} label="Loading your cards" /></Page>;
  const collection = library.collection;
  const noCards = <Empty icon="cards" title="No cards yet" action={<ButtonLink look="main" to="/add">Add cards</ButtonLink>} />;
  const hasCards = library.stacks.printing.length > 0;
  if (hasCards && !hadCards) setHadCards(true);
  // The line of the last card of all stays until its change is finished.
  if (!collection || (!hasCards && !hadCards)) return <Page title={title}>{noCards}</Page>;
  const keyAt = (row: number) => keyOf(collection, result.stack[row]!);
  const { rows, copies } = result.totals;
  const isFiltered = filter.text.trim() !== "" || activeFilters(filter).length > 0;
  const shown = beside || all ? rows : Math.min(rows, FEW);
  return (
    <Page title={title} isOld={isOld} intro={<>Of <b>{collectionName(file)}</b></>} actions={<div className="add-top"><ButtonLink to="/add"><Icon name="plus" />Add or remove</ButtonLink><MenuButton label="More" entries={[undo]} /></div>}>
      <div className="add-bar">
        <SearchInput label="Search these cards" value={typed} onChange={search} />
        <Chips label="Filters">{filters.chips}</Chips>
        <MenuButton label={`Sort: ${SORT_LABELS[sort.key]}`} entries={sorts}><Icon name="sort" /><span className="add-sort">{SORT_LABELS[sort.key]}</span></MenuButton>
      </div>
      <div className={beside ? "add-page add-page--beside" : "add-page"}>
        <div className="add-main">
          <p className="add-match" role="status"><b>{counted(copies, "copy")}</b> in {rows === 1 ? "1 line" : `${rows.toLocaleString("en-US")} lines`}{isFiltered && (rows === 1 ? " matches" : " match")}</p>
          <RightClick run={takeFrom(lines)}><CardSummaries library={library}>
            <VirtualList
              id="add-collection"
              label="Copies"
              count={shown}
              rowHeight={beside ? 64 : 84}
              keyAt={keyAt}
              empty={hasCards ? <Empty icon="search" title="No card matches" action={<Button onClick={clear}>Clear search and filters</Button>} /> : noCards}
              render={(row) => {
                const stack = result.stack[row]!;
                const key = keyAt(row);
                return <StackLine key={`${file} ${key}`} library={library} overview={overview} file={file} stack={stack} line={key} lines={lines} />;
              }}
            />
          </CardSummaries></RightClick>
          {shown < rows && <Button look="quiet" onClick={() => setAll(true)}>{rows - shown === 1 ? "1 more line" : `${(rows - shown).toLocaleString("en-US")} more lines`}</Button>}
        </div>
        {rows > 0 && <ChangeAll key={begun} library={library} file={file} stacks={[...result.stack]} isFiltered={isFiltered} />}
      </div>
      {filters.dialogs}
    </Page>
  );
}

const KEEP = "keep";
const NONE = "none";
const EDITIONS = [KEEP, "1st", "unlimited"];
/** So that a storage can be called "keep" too. */
const placeOf = (name: string) => `=${name}`;

function ChangeAll({ library, file: opened, stacks, isFiltered }: { library: Library; file: string; stacks: number[]; isFiltered: boolean }) {
  const file = useFormCollection(opened).file!;
  const { vocabulary } = library;
  // As chosen last. The button says how many copies change and whether they move, and nothing happens before it is pressed.
  const [language, setLanguage] = useChoice("add_change.language", KEEP, [KEEP, ...vocabulary.languages.map(({ id }) => id)]);
  const [condition, setCondition] = useChoice("add_change.condition", KEEP, [KEEP, ...vocabulary.conditions.map(({ id }) => id)]);
  const [edition, setEdition] = useChoice("add_change.edition", KEEP, EDITIONS);
  const [storage, setStorage] = useChoice("add_change.storage", KEEP, [KEEP, NONE, ...library.storages.map(({ name }) => placeOf(name))]);
  const copies = copiesIn(library, stacks);
  const { field, note } = useGuard(!isFiltered, copies);
  const send = useBatches();
  const run = (form: HTMLFormElement, operations: Batch["operations"], text: string) => {
    if (!fieldsReady(form, [field])) return;
    if (operations.length === 0) say("They are like this already");
    else send.add({ file, operations, text, onDone: () => field.set("") });
  };
  const changes: Changes = {
    ...(language !== KEEP && { language }),
    ...(condition !== KEEP && { condition }),
    ...(edition !== KEEP && { firstEdition: edition === "1st" }),
    ...(storage !== KEEP && { storage: storage === NONE ? null : storage.slice(1) }),
  };
  const chosen = Object.keys(changes);
  const operations = chosen.length === 0 ? [] : changeOperations(library, stacks, changes, (stack) => entryOf(library, stack));
  // Those that are like this already are not counted.
  const words = changeWords(operations);
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (chosen.length === 0) {
      say("Choose what to change first");
      return;
    }
    run(event.currentTarget, operations, words.done);
  };
  return (
    <form className="add-form add-beside" aria-labelledby="change-all" onSubmit={submit}>
      <h2 id="change-all">Change all {copies.toLocaleString("en-US")}</h2>
      <Select label="Language" value={language} onChange={(event) => setLanguage(event.target.value)}>
        <option value={KEEP}>Keep</option>
        {vocabulary.languages.map((one) => <option key={one.id} value={one.id}>{one.label}</option>)}
      </Select>
      <Select label="Condition" value={condition} onChange={(event) => setCondition(event.target.value)}>
        <option value={KEEP}>Keep</option>
        {vocabulary.conditions.map((one) => <option key={one.id} value={one.id}>{one.label}</option>)}
      </Select>
      <Select label="Edition" value={edition} onChange={(event) => setEdition(event.target.value)}>
        <option value={KEEP}>Keep</option>
        <option value="1st">1st edition</option>
        <option value="unlimited">Unlimited</option>
      </Select>
      <Select label="Storage" value={storage} onChange={(event) => setStorage(event.target.value)}>
        <option value={KEEP}>Keep</option>
        <option value={NONE}>No storage</option>
        {library.storages.map(({ name }) => <option key={name} value={placeOf(name)}>{name}</option>)}
      </Select>
      {note(`change your whole collection, ${counted(copies, "copy")}`)}
      <Button look="main" type="submit" busy={send.waiting > 0}>{chosen.length === 0 ? `Change ${counted(copies, "copy")}` : words.button}</Button>
      <Button
        look="danger"
        busy={send.waiting > 0}
        onClick={(event) => run(event.currentTarget.form!, stacks.map((stack) => ({ op: "remove", entry: entryOf(library, stack) })), `Removed ${counted(copies, "copy")}`)}
      >
        Remove all {copies.toLocaleString("en-US")}
      </Button>
      <PartsSaved progress={send.progress} />
      <NotSavedNote change={send} />
    </form>
  );
}
