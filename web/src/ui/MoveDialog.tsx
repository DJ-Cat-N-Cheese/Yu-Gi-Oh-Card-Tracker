import "./MoveDialog.css";

import { type FormEvent, useState } from "react";

import type { Library } from "../data/library";
import { copiesIn, MOST_AT_ONCE, type Target } from "../data/move";
import { sectionPosition } from "../data/positions";
import { usePreferences } from "../data/preferences";
import { fold } from "../data/text";
import { Button } from "./Button";
import { Dialog } from "./Dialog";
import { SearchInput, TextField } from "./Field";
import { counted } from "./Figures";
import { Icon } from "./Icon";
import { List, Row } from "./Row";
import { Segmented } from "./Segmented";
import { fieldsReady, useField } from "./useField";

const SEARCH_FROM = 8;

interface MoveProps {
  library: Library;
  /** The copies to move. */
  stacks: readonly number[];
  /** How many of them, if not all. */
  copies?: number | undefined;
  /** The sections of the storage that is open, as places of their own above the storages. */
  sections?: { storage: string; names: readonly string[] } | undefined;
  onMove: (target: Target) => void;
}

/** Where to: the three storages used last, then all of them, then a new one. Nothing is chosen in advance. See `useMove`. */
export function MoveDialog({ open, onClose, ...rest }: MoveProps & { open: boolean; onClose: () => void }) {
  const now = rest.copies ?? copiesIn(rest.library, rest.stacks);
  const [count, setCount] = useState(now); // stays while the window closes, when nothing is chosen any more
  if (open && now !== count) setCount(now);
  return (
    <Dialog open={open} onClose={onClose} title={`Move ${counted(count, "copy")} to`} actions={<Button onClick={onClose}>Cancel</Button>}>
      <Places {...rest} />
    </Dialog>
  );
}

function Places({ library: { storages }, stacks, sections, onMove }: MoveProps) {
  const last = usePreferences()?.recent_storages ?? [];
  const [text, setText] = useState("");
  const [creating, setCreating] = useState(storages.length === 0);
  const name = useField("", (value) => {
    if (value.trim() === "") return "Enter a name";
    if (/[/\\]/.test(value)) return "Use a name without / and \\";
    return storages.some((one) => fold(one.name) === fold(value)) ? "There is a storage with this name" : undefined;
  });
  const [type, setType] = useState<"Binder" | "Box">("Box");
  if (stacks.length > MOST_AT_ONCE) return <p>These are {stacks.length.toLocaleString("en-US")} kinds of copies. At most {MOST_AT_ONCE.toLocaleString("en-US")} can be moved in one step, so that Undo can bring back all of them. Filter the list, then move the rest.</p>;

  const recent = last.filter((one) => storages.some((storage) => storage.name === one));
  const words = fold(text).split(" ").filter(Boolean);
  const found = storages.filter((storage) => words.every((word) => fold(storage.name).includes(word)));
  const place = (storage: string) => <Row key={storage} title={storage} before={<span className="thumb"><Icon name="storage" /></span>} onOpen={() => onMove({ to: storage })} />;
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (fieldsReady(event.currentTarget, [name])) onMove({ to: name.value.trim(), make: type });
  };
  return (
    <div className="move">
      {sections && !text && (
        <section aria-label={`In ${sections.storage}`}>
          <h3>In {sections.storage}</h3>
          <List label={`In ${sections.storage}`}>
            {sections.names.map((section) => <Row key={section} title={section} before={<span className="thumb"><Icon name="list" /></span>} onOpen={() => onMove({ to: sections.storage, position: sectionPosition(section) })} />)}
            <Row title="No section" before={<span className="thumb"><Icon name="close" /></span>} onOpen={() => onMove({ to: sections.storage, position: null })} />
          </List>
        </section>
      )}
      {recent.length > 0 && storages.length > recent.length && !text && <section aria-label="Used last"><h3>Used last</h3><List label="Used last">{recent.map(place)}</List></section>}
      {storages.length > 0 && (
        <section aria-label="All storages">
          <h3>All storages</h3>
          {storages.length >= SEARCH_FROM && <SearchInput label="Search storages" value={text} onChange={setText} />}
          <List label="All storages">
            {found.map((storage) => place(storage.name))}
            {!text && <Row title="No storage" before={<span className="thumb"><Icon name="close" /></span>} onOpen={() => onMove({ to: null })} />}
          </List>
          {found.length === 0 && <p className="small">No storage matches.</p>}
        </section>
      )}
      {creating ? (
        <form className="move-new" onSubmit={submit}>
          <h3>New storage</h3>
          <TextField label="Name" {...name.props} />
          <Segmented label="Kind" value={type} onChange={setType} options={[{ value: "Box", label: "Box" }, { value: "Binder", label: "Binder" }]} />
          <Button look="main" type="submit">Create and move here</Button>
        </form>
      ) : <Button onClick={() => setCreating(true)}><Icon name="plus" />New storage</Button>}
    </div>
  );
}
