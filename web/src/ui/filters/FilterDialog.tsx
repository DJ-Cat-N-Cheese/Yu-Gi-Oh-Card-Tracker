import "./filters.css";

import { useMemo, useState } from "react";

import type { Library } from "../../data/library";
import { type Filter, FILTER_LABELS, filterOptions } from "../../data/query/filter";
import { fold } from "../../data/text";
import { Button } from "../Button";
import { Dialog } from "../Dialog";
import { CheckBox, SearchInput } from "../Field";

export type ListFilter = keyof ReturnType<typeof filterOptions>;
const SEARCH_FROM = 12;
const MOST = 80;

/** The choice of one filter: tick any number, the page behind follows at once. */
export function FilterDialog({ name, library, filter, onChange, onClose }: { name: ListFilter | undefined; library: Library; filter: Filter; onChange: (filter: Filter) => void; onClose: () => void }) {
  const [last, setLast] = useState<ListFilter>("sets"); // stays while the window closes
  if (name && name !== last) setLast(name);
  const shown = name ?? last;
  const chosen = filter[shown];
  return (
    <Dialog
      open={name !== undefined}
      onClose={onClose}
      title={FILTER_LABELS[shown]}
      actions={
        <>
          <Button disabled={chosen.length === 0} onClick={() => onChange({ ...filter, [shown]: [] })}>Clear</Button>
          <Button look="main" onClick={onClose}>Show</Button>
        </>
      }
    >
      <Options key={shown} name={shown} library={library} chosen={chosen} onChange={(values) => onChange({ ...filter, [shown]: values })} />
    </Dialog>
  );
}

export function Options({ name, library, chosen, onChange }: { name: ListFilter; library: Library; chosen: string[]; onChange: (values: string[]) => void }) {
  const [text, setText] = useState("");
  const [first] = useState(chosen); // chosen ones stand on top, but do not jump while ticking
  const all = useMemo(() => {
    const options = filterOptions(library)[name];
    return [...options.filter(({ value }) => first.includes(value)), ...options.filter(({ value }) => !first.includes(value))];
  }, [library, name, first]);
  const words = fold(text).split(" ").filter(Boolean);
  const found = all.filter(({ label, hint = "" }) => {
    const place = fold(`${label} ${hint}`);
    return words.every((word) => place.includes(word));
  });
  return (
    <div className="filter-options">
      {all.length > SEARCH_FROM && <SearchInput label={`Search ${FILTER_LABELS[name].toLowerCase()}`} value={text} onChange={setText} />}
      <fieldset>
        <legend className="sr">{FILTER_LABELS[name]}</legend>
        {found.slice(0, MOST).map(({ value, label, hint }) => (
          <CheckBox
            key={value}
            label={name === "sets" ? <>{label} <small>{hint}</small></> : label}
            checked={chosen.includes(value)}
            onChange={(event) => onChange(event.target.checked ? [...chosen, value] : chosen.filter((other) => other !== value))}
          />
        ))}
      </fieldset>
      {found.length > MOST && <p className="small">{(found.length - MOST).toLocaleString("en-US")} more. Type to find them.</p>}
      {found.length === 0 && <p className="small">Nothing found</p>}
    </div>
  );
}
