import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";

import { api, take } from "../../api/client";
import { messageOf } from "../../api/errors";
import { useChange } from "../../data/change";
import type { Library } from "../../data/library";
import { useFormStart } from "../../data/formStart";
import { filterOptions } from "../../data/query/filter";
import { sayWithUndo } from "../../data/undo";
import { Button } from "../../ui/Button";
import { ChangedMeanwhile } from "../../ui/ChangedMeanwhile";
import { Dialog } from "../../ui/Dialog";
import { Select, TextArea, TextField } from "../../ui/Field";
import { Loading } from "../../ui/Loading";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { say } from "../../ui/say";
import { fullCardQuery, type FullCard, type Schemas } from "./queries";

type Changes = Schemas["CardFieldsChange"];
const NUMBERS = [["atk", "ATK"], ["def", "DEF"], ["level", "Level or rank"], ["scale", "Pendulum scale"], ["linkval", "Link number"]] as const;
const TEXTS = [["name", "Name"], ["race", "Type, such as Dragon or Counter"], ["archetype", "Archetype"]] as const;

/** `?` is a value of its own on some cards and is stored as -1. Empty: the card has none. Undefined: no number. */
export function readValue(text: string): number | null | undefined {
  const typed = text.trim();
  if (typed === "") return null;
  if (typed === "?") return -1;
  return /^\d{1,5}$/.test(typed) ? Number(typed) : undefined;
}
const valueText = (value: number | null | undefined): string => (value === null || value === undefined ? "" : value < 0 ? "?" : String(value));

const textsOf = (full: FullCard): Record<string, string> => Object.fromEntries([...TEXTS.map(([key]) => [key, full[key] ?? ""]), ["desc", full.desc], ["attribute", full.attribute ?? ""]]);
const numbersOf = (full: FullCard): Record<string, string> => Object.fromEntries(NUMBERS.map(([key]) => [key, valueText(full[key])]));
const FIELDS = Object.fromEntries([...TEXTS, ...NUMBERS, ["desc", "Card text"], ["attribute", "Attribute"]].map(([key, label]) => [key, [label]])) as Record<string, [string]>;
const partOf = (all: Record<string, string>, put: Partial<Record<string, string>>) => Object.fromEntries(Object.entries(all).map(([key, value]) => [key, put[key] ?? value]));

/** Corrects what the catalog says about a card. The correction stays when the catalog is updated. */
export function CorrectCardDialog({ open, onClose, library, card }: { open: boolean; onClose: () => void; library: Library; card: number }) {
  const { data, error, refetch } = useQuery({ ...fullCardQuery(library.cards.id[card]!), enabled: open });
  return (
    <Dialog open={open} onClose={onClose} title="Correct card">
      {data
        ? <CorrectForm library={library} full={data} onClose={onClose} />
        : error ? <Note kind="bad" action={<Button small onClick={() => void refetch()}>Try again</Button>}>The card could not be loaded. {messageOf(error)}</Note> : <Loading lines={5} label="Loading the card" />}
    </Dialog>
  );
}

function CorrectForm({ library, full, onClose }: { library: Library; full: FullCard; onClose: () => void }) {
  const path = { card_id: full.id };
  const client = useQueryClient();
  const [texts, setTexts] = useState(() => textsOf(full));
  const [numbers, setNumbers] = useState(() => numbersOf(full));
  const [checked, setChecked] = useState(false);
  const form = useFormStart({ ...textsOf(full), ...numbersOf(full) }, { ...texts, ...numbers }, (put) => {
    setTexts((all) => partOf(all, put));
    setNumbers((all) => partOf(all, put));
  });
  const save = useChange<Changes, Schemas["EditedCard"]>({
    send: (body, once) => take(api.PATCH("/api/v1/db/cards/{card_id}", { params: { path }, body, headers: once })),
    refreshes: ["app"],
    onSaved: (saved) => {
      const back = saved?.undo;
      if (back) sayWithUndo(client, "Card corrected", ["app"], (once) => take(api.POST("/api/v1/db/cards/{card_id}/undo", { params: { path }, body: back, headers: once })));
      else say("Card corrected");
      onClose();
    },
  });
  const forget = useChange<null, unknown>({
    send: (_, once) => take(api.DELETE("/api/v1/db/cards/{card_id}/edits", { params: { path, query: { part: "fields" } }, headers: once })),
    refreshes: ["app"],
    onSaved: () => {
      say("Corrections removed. The catalog's own values come with its next update.");
      onClose();
    },
  });
  const wrong = (key: string): string | undefined => {
    if (key === "name") return texts.name?.trim() ? undefined : "Enter the name.";
    return key in numbers && readValue(numbers[key]!) === undefined ? "Enter a number, ? or nothing." : undefined;
  };
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (save.problem?.saved === "unknown") return save.again(); // first it has to be known
    if (!form.isClear()) return;
    setChecked(true);
    if (["name", ...Object.keys(numbers)].some(wrong)) {
      const { currentTarget } = event;
      requestAnimationFrame(() => currentTarget.querySelector<HTMLElement>('[aria-invalid="true"]')?.focus());
      return;
    }
    // Only what was changed: every field that is sent stays a correction for good.
    const changes: Record<string, string | number | null> = {};
    for (const [key, text] of Object.entries(texts)) if (text.trim() !== String(full[key as keyof FullCard] ?? "").trim()) changes[key] = text.trim() || (key === "desc" ? "" : null);
    for (const [key] of NUMBERS) if (numbers[key] !== valueText(full[key])) changes[key] = readValue(numbers[key]!)!;
    if (Object.keys(changes).length === 0) return onClose();
    save.run({ ...changes, expected: Object.fromEntries(Object.keys(changes).map((key) => [key, full[key as keyof FullCard] ?? null])) } as Changes);
  };
  return (
    <form onSubmit={submit}>
      <p className="small">Only for what is wrong in the catalog. Your correction stays when the catalog is updated.</p>
      {TEXTS.map(([key, label]) => (
        <TextField key={key} label={label} value={texts[key]} error={checked ? wrong(key) : undefined} onChange={(event) => setTexts({ ...texts, [key]: event.target.value })} />
      ))}
      <Select label="Attribute" value={texts.attribute} onChange={(event) => setTexts({ ...texts, attribute: event.target.value })}>
        <option value="">None</option>
        {filterOptions(library).attributes.map(({ value, label }) => <option key={value} value={value}>{label}</option>)}
      </Select>
      <div className="card-numbers">
        {NUMBERS.map(([key, label]) => (
          <TextField key={key} label={label} inputMode="text" autoComplete="off" value={numbers[key]} error={checked ? wrong(key) : undefined} onChange={(event) => setNumbers({ ...numbers, [key]: event.target.value })} />
        ))}
      </div>
      <TextArea label="Card text" rows={6} value={texts.desc} onChange={(event) => setTexts({ ...texts, desc: event.target.value })} />
      <ChangedMeanwhile form={form} fields={FIELDS} />
      <NotSavedNote change={save} />
      <NotSavedNote change={forget} />
      <div className="actions">
        <Button look="quiet" busy={forget.busy} onClick={() => forget.run(null)}>Remove my corrections</Button>
        <Button onClick={onClose}>Cancel</Button>
        <Button look="main" type="submit" busy={save.busy}>Save</Button>
      </div>
    </form>
  );
}
