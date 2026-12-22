import "./add.css";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useMemo, useState } from "react";

import { api, take } from "../../api/client";
import { messageOf } from "../../api/errors";
import { keyOf, takeChange, useCollectionChange } from "../../data/collectionChange";
import { lastChangesQuery } from "../../data/history";
import { useUndoEntry } from "../../data/lastUndo";
import { entryOf, type Library } from "../../data/library";
import { copiesIn, MOST_AT_ONCE } from "../../data/move";
import { collectionName } from "../../data/openCollection";
import { useOpenLibrary } from "../../data/openLibrary";
import { evaluate, SORT_LABELS } from "../../data/query/evaluate";
import { activeFilters, type Filter } from "../../data/query/filter";
import { overviewQuery } from "../../data/rowPicture";
import { sayDone } from "../../data/undo";
import { useAddressFilter } from "../../data/useAddressFilter";
import { Button, ButtonLink } from "../../ui/Button";
import { Chips } from "../../ui/Chip";
import { SearchInput, Select } from "../../ui/Field";
import { counted } from "../../ui/Figures";
import type { ListFilter } from "../../ui/filters/FilterDialog";
import { useFilters } from "../../ui/filters/useFilters";
import { Icon } from "../../ui/Icon";
import { LargePicture } from "../../ui/LargePicture";
import { Loading } from "../../ui/Loading";
import { MenuButton } from "../../ui/Menu";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Empty, Page } from "../../ui/Page";
import { say } from "../../ui/say";
import { fieldsReady } from "../../ui/useField";
import { useMedia } from "../../ui/useMedia";
import { VirtualList } from "../../ui/Virtual";
import { type Changes, changeOperations } from "./copies";
import { useGuard } from "./Guard";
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
  const { sort, entries: sorts } = useSort(question, "name");
  const [all, setAll] = useState(false);
  const beside = useMedia("(min-width: 1100px)");
  const undo = useUndoEntry();
  const overview = useQuery(overviewQuery).data;
  const file = open.file ?? "";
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
  if (!collection || library.stacks.printing.length === 0) {
    return <Page title={title}><Empty icon="cards" title="No cards yet" action={<ButtonLink look="main" to="/add">Add by hand</ButtonLink>} /></Page>;
  }
  const { rows, copies } = result.totals;
  const isFiltered = filter.text.trim() !== "" || activeFilters(filter).length > 0;
  const shown = beside || all ? rows : Math.min(rows, FEW);
  return (
    <Page title={title} isOld={isOld} intro={<>Of <b>{collectionName(file)}</b></>} actions={<div className="add-top"><ButtonLink to="/add"><Icon name="plus" />Add by hand</ButtonLink></div>}>
      <div className="add-bar">
        <SearchInput label="Search these cards" value={typed} onChange={search} />
        <Chips label="Filters">{filters.chips}</Chips>
        <MenuButton label={`Sort: ${SORT_LABELS[sort.key]}`} entries={sorts}><Icon name="sort" /><span className="add-sort">{SORT_LABELS[sort.key]}</span></MenuButton>
        <MenuButton label="More" entries={[undo]} />
      </div>
      <div className={beside ? "add-page add-page--beside" : "add-page"}>
        <div className="add-main">
          <p className="add-match" role="status"><b>{counted(copies, "copy")}</b> in {rows === 1 ? "1 line" : `${rows.toLocaleString("en-US")} lines`}{isFiltered && (rows === 1 ? " matches" : " match")}</p>
          {rows === 0 ? <Empty icon="search" title="No card matches" action={<Button onClick={clear}>Clear search and filters</Button>} /> : (
            <LargePicture>
              <VirtualList
                id="add-collection"
                label="Copies"
                count={shown}
                rowHeight={beside ? 64 : 84}
                render={(row) => {
                  const stack = result.stack[row]!;
                  return <StackLine key={keyOf(collection, stack)} library={library} overview={overview} file={file} stack={stack} />;
                }}
              />
            </LargePicture>
          )}
          {shown < rows && <Button look="quiet" onClick={() => setAll(true)}>{rows - shown === 1 ? "1 more line" : `${(rows - shown).toLocaleString("en-US")} more lines`}</Button>}
        </div>
        {rows > 0 && <ChangeAll key={file} library={library} file={file} stacks={[...result.stack]} isFiltered={isFiltered} />}
      </div>
      {filters.dialogs}
    </Page>
  );
}

const KEEP = "keep";
const NONE = "none";
/** So that a storage can be called "keep" too. */
const placeOf = (name: string) => `=${name}`;

function ChangeAll({ library, file, stacks, isFiltered }: { library: Library; file: string; stacks: number[]; isFiltered: boolean }) {
  const { vocabulary } = library;
  const client = useQueryClient();
  const [language, setLanguage] = useState(KEEP);
  const [condition, setCondition] = useState(KEEP);
  const [edition, setEdition] = useState(KEEP);
  const [storage, setStorage] = useState(KEEP);
  const copies = copiesIn(library, stacks);
  const { field, note } = useGuard(!isFiltered, copies);
  const send = useCollectionChange<{ operations: ReturnType<typeof changeOperations>; text: string }>({
    send: ({ operations, text }, once) =>
      takeChange(take(api.POST("/api/v1/collections/{filename}/batch", {
        params: { path: { filename: file }, query: { response: "summary" } },
        body: { operations, description: text },
        headers: once,
      }))),
    onSaved: (saved, { text }) => {
      sayDone(client, text, saved);
      field.set("");
    },
  });
  const run = (form: HTMLFormElement, operations: ReturnType<typeof changeOperations>, text: string) => {
    if (!fieldsReady(form, [field])) return;
    if (operations.length === 0) say("They are like this already");
    else if (operations.length > MOST_AT_ONCE) say(`At most ${MOST_AT_ONCE.toLocaleString("en-US")} lines can be changed in one step. Filter the list first.`, { bad: true });
    else send.run({ operations, text });
  };
  const changes: Changes = {
    ...(language !== KEEP && { language }),
    ...(condition !== KEEP && { condition }),
    ...(edition !== KEEP && { firstEdition: edition === "1st" }),
    ...(storage !== KEEP && { storage: storage === NONE ? null : storage.slice(1) }),
  };
  const chosen = Object.keys(changes);
  const onlyMoves = chosen.length === 1 && storage !== KEEP;
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (chosen.length === 0) {
      say("Choose what to change first");
      return;
    }
    const entry = (stack: number) => entryOf(library, stack);
    run(event.currentTarget, changeOperations(library, stacks, changes, entry), `${onlyMoves ? "Moved" : "Changed"} ${counted(copies, "copy")}`);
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
      <Button look="main" type="submit" busy={send.busy}>{onlyMoves ? "Move" : "Change"} {counted(copies, "copy")}</Button>
      <Button
        look="danger"
        busy={send.busy}
        onClick={(event) => run(event.currentTarget.form!, stacks.map((stack) => ({ op: "remove", entry: entryOf(library, stack) })), `Removed ${counted(copies, "copy")}`)}
      >
        Remove all {copies.toLocaleString("en-US")}
      </Button>
      <p className="small">Undo takes it back as one step.</p>
      <NotSavedNote change={send} />
    </form>
  );
}
