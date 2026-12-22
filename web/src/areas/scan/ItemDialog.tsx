import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useId, useState } from "react";

import { api, take } from "../../api/client";
import type { components } from "../../api/schema";
import { useChange } from "../../data/change";
import type { Library } from "../../data/library";
import { Button, ButtonLink } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { Select, TextField } from "../../ui/Field";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { cardsOf, type Item, printingsQuery, sayStep, useItemsChange } from "./data";

type Schemas = components["schemas"];
type Condition = Schemas["ScanItemsBatch"]["condition"];

/** What is to be changed: one card, or several at once. */
export function ChangeDialog({ items, library, onClose, onDone }: { items: readonly Item[] | undefined; library: Library | undefined; onClose: () => void; onDone?: () => void }) {
  const form = useId();
  const [busy, setBusy] = useState(false);
  const only = items?.length === 1 ? items[0] : undefined;
  const done = () => {
    setBusy(false);
    onDone?.();
    onClose();
  };
  const props = { id: form, library, onBusy: setBusy, onDone: done };
  return (
    <Dialog
      open={items !== undefined} onClose={onClose} title={only ? (only.name ?? "Card") : `Change ${cardsOf(items?.length ?? 0)}`}
      actions={<><Button onClick={onClose}>Cancel</Button><Button look="main" type="submit" form={form} busy={busy}>Change</Button></>}
    >
      {only ? <OneForm {...props} item={only} /> : items && <SeveralForm {...props} items={items} />}
    </Dialog>
  );
}

interface FormProps {
  id: string;
  library: Library | undefined;
  onBusy: (busy: boolean) => void;
  onDone: () => void;
}

const Languages = ({ library }: { library: Library | undefined }) => library?.vocabulary.languages.map(({ id, label }) => <option key={id} value={id}>{label}</option>);
const Conditions = ({ library }: { library: Library | undefined }) => library?.vocabulary.conditions.map(({ id, label }) => <option key={id} value={id}>{label}</option>);
const Storages = ({ library }: { library: Library | undefined }) => library?.storages.map(({ name }) => <option key={name} value={name}>{name}</option>);

function OneForm({ id, item, library, onBusy, onDone }: FormProps & { item: Item }) {
  const client = useQueryClient();
  const clear = item.state === "ready"; // otherwise what it is belongs to its question in Review
  const { data: printings = [] } = useQuery({ ...printingsQuery(item.card_id ?? 0), enabled: clear && item.card_id !== null });
  const current = printings.find((one) => one.set_code === item.set_code && one.rarity === item.rarity && (one.image_id === null || one.image_id === item.image_id));
  const [chosen, setChosen] = useState<string>();
  const [language, setLanguage] = useState(item.language ?? "");
  const [edition, setEdition] = useState(item.first_edition ? "first" : "unlimited");
  const [condition, setCondition] = useState(item.condition);
  const [storage, setStorage] = useState(item.storage ?? "");
  const [position, setPosition] = useState(item.position ?? "");
  const change = useChange({
    send: (body: Schemas["ScanItemChange"], once) => take(api.PATCH("/api/v1/scan/items/{item_id}", { params: { path: { item_id: item.id } }, body, headers: once })),
    refreshes: ["scan", "review"],
    onSaved: (saved) => {
      sayStep(client, `${item.name ?? "Card"} changed`, saved?.undo_id);
      onBusy(false);
      onDone();
    },
    onNotSaved: () => onBusy(false),
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const body: Schemas["ScanItemChange"] = {
      revision: item.revision,
      ...(condition !== item.condition && { condition: condition as Condition }),
      ...(storage !== (item.storage ?? "") && { storage: storage || null }),
      ...(position.trim() !== (item.position ?? "") && { position: position.trim() || null }),
      ...(clear && language !== item.language && { language }),
      ...(clear && (edition === "first") !== item.first_edition && { first_edition: edition === "first" }),
      ...(clear && chosen !== undefined && chosen !== current?.id && { printing_id: chosen }),
    };
    if (Object.keys(body).length === 1) return onDone();
    onBusy(true);
    change.run(body);
  };
  const images = [...new Set(printings.map(({ image_id: image }) => image))];
  return (
    <form id={id} className="scan-form" onSubmit={submit}>
      {clear ? (
        <>
          <Select label="Printing" value={chosen ?? current?.id ?? ""} onChange={({ target }) => setChosen(target.value)}>
            {!current && <option value="">{[item.set_code, item.rarity].filter(Boolean).join(", ")}</option>}
            {printings.map((one) => (
              <option key={one.id} value={one.id}>{[one.set_code, one.rarity, images.length > 1 && one.image_id !== null && `Artwork ${images.indexOf(one.image_id) + 1}`].filter(Boolean).join(", ")}</option>
            ))}
          </Select>
          <div className="scan-pair">
            <Select label="Language" value={language} onChange={({ target }) => setLanguage(target.value)}><Languages library={library} /></Select>
            <Select label="Edition" value={edition} onChange={({ target }) => setEdition(target.value)}>
              <option value="unlimited">Unlimited</option>
              <option value="first">1st Edition</option>
            </Select>
          </div>
        </>
      ) : <p>What this card is, you decide in Review. <ButtonLink small to={`/review?card=${item.id}`}>Answer in Review</ButtonLink></p>}
      <Select label="Condition" value={condition} onChange={({ target }) => setCondition(target.value)}><Conditions library={library} /></Select>
      <div className="scan-pair">
        <Select label="Storage" value={storage} onChange={({ target }) => setStorage(target.value)}><option value="">No storage</option><Storages library={library} /></Select>
        <TextField label="Position" value={position} autoComplete="off" onChange={({ target }) => setPosition(target.value)} />
      </div>
      <NotSavedNote change={change} />
    </form>
  );
}

const KEEP = "keep";

function SeveralForm({ id, items, library, onBusy, onDone }: FormProps & { items: readonly Item[] }) {
  const [condition, setCondition] = useState(KEEP);
  const [storage, setStorage] = useState(KEEP);
  const [language, setLanguage] = useState(KEEP);
  const [edition, setEdition] = useState(KEEP);
  const open = items.filter(({ state }) => state !== "ready").length;
  const change = useItemsChange(onDone, () => onBusy(false));
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const what = {
      ...(condition !== KEEP && { condition: condition as Condition }),
      ...(storage !== KEEP && { storage: storage || null }),
      ...(language !== KEEP && { language }),
      ...(edition !== KEEP && { first_edition: edition === "first" }),
    };
    if (Object.keys(what).length === 0) return onDone();
    onBusy(true);
    change.run({ action: "change", items: items.map((item) => ({ id: item.id, revision: item.revision })), ...what });
  };
  const keep = <option value={KEEP}>Leave as it is</option>;
  return (
    <form id={id} className="scan-form" onSubmit={submit}>
      <Select label="Condition" value={condition} onChange={({ target }) => setCondition(target.value)}>{keep}<Conditions library={library} /></Select>
      <Select label="Storage" value={storage} onChange={({ target }) => setStorage(target.value)}>{keep}<option value="">No storage</option><Storages library={library} /></Select>
      {open === 0 ? (
        <>
          <Select label="Language" value={language} onChange={({ target }) => setLanguage(target.value)}>{keep}<Languages library={library} /></Select>
          <Select label="Edition" value={edition} onChange={({ target }) => setEdition(target.value)}>
            {keep}
            <option value="unlimited">Unlimited</option>
            <option value="first">1st Edition</option>
          </Select>
        </>
      ) : <p className="small">{cardsOf(open)} still have an open question. Language and edition can be changed after that.</p>}
      <NotSavedNote change={change} />
    </form>
  );
}
