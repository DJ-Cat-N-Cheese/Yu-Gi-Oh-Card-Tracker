import { useState } from "react";

import { collectionName } from "../../data/openCollection";
import { Button } from "../../ui/Button";
import { Chips, FilterChip } from "../../ui/Chip";
import { Dialog } from "../../ui/Dialog";
import { type EditionSaid, editionSaid } from "../../data/scan";
import { CheckBox, Select } from "../../ui/Field";
import type { Settings, SettingsChange } from "./data";
import { Place } from "./ItemRow";
import { NextSlot } from "./ScanSettings";
import type { Target } from "./useTarget";

interface NewCardsProps {
  settings: Settings;
  target: Target;
  onChange: (change: SettingsChange) => void;
}

const EDITIONS: Record<`${EditionSaid}`, string> = { ask: "Read from each card", true: "Mostly 1st Edition", false: "Mostly Unlimited", mixed: "Mixed" };
const saidIn = ({ first_edition: first, mixed_editions: mixed }: Settings["same_for_all"]): EditionSaid => first ?? (mixed ? "mixed" : "ask");

/** Where the scanned cards go and how they are saved, always in view, with everything the owner said about all of them. */
export function NewCards({ settings, target, onChange }: NewCardsProps) {
  const [open, setOpen] = useState(false);
  const { defaults, same_for_all: same, auto_slot: slot } = settings;
  const { vocabulary } = target.library ?? {};
  const condition = vocabulary?.conditions.find(({ id }) => id === defaults.condition)?.label ?? defaults.condition;
  const language = same.language && (vocabulary?.languages.find(({ id }) => id === same.language)?.label ?? same.language);
  const edition = saidIn(same);
  const ask = () => setOpen(true);
  return (
    <div className="scan-new">
      <span className="small">New in</span> <b>{target.name || (target.asks ? "choose a collection" : "no collection")}</b>
      <span>{condition}</span>
      <Place storage={defaults.storage} position={slot.enabled ? `P${slot.page}-S${slot.slot}` : null} />
      {(language || edition !== "ask") && (
        <Chips label="Said for all cards here">
          {language && <FilterChip label="Language" value={`All ${language}`} onOpen={ask} onClear={() => onChange({ same_for_all: { language: null } })} />}
          {edition !== "ask" && <FilterChip label="Edition" value={EDITIONS[`${edition}`]} onOpen={ask} onClear={() => onChange({ same_for_all: editionSaid("ask") })} />}
        </Chips>
      )}
      <Button small aria-haspopup="dialog" onClick={ask}>Change</Button>
      <Dialog open={open} onClose={() => setOpen(false)} title="New cards" actions={<Button look="main" onClick={() => setOpen(false)}>Done</Button>}>
        <NewCardsForm settings={settings} target={target} onChange={onChange} />
      </Dialog>
    </div>
  );
}

function NewCardsForm({ settings: { defaults, same_for_all: same, auto_slot: slot }, target: { file, files, library }, onChange }: NewCardsProps) {
  const { vocabulary, storages = [] } = library ?? {};
  const language = same.language ?? defaults.language;
  const known = storages.some(({ name }) => name === defaults.storage);
  return (
    <div className="scan-form">
      <Select label="Collection" value={file ?? ""} onChange={({ target: { value } }) => onChange({ collection: value, defaults: { storage: null } })}>
        {!file && <option value="" disabled>Choose</option>}
        {(files ?? (file ? [file] : [])).map((one) => <option key={one} value={one}>{collectionName(one)}</option>)}
      </Select>
      <Select label="Storage" value={defaults.storage ?? ""} onChange={({ target: { value } }) => onChange({ defaults: { storage: value || null } })}>
        <option value="">No storage</option>
        {defaults.storage && !known && <option value={defaults.storage}>{defaults.storage}</option>}
        {storages.map(({ name }) => <option key={name} value={name}>{name}</option>)}
      </Select>
      <Select label="Condition" value={defaults.condition} onChange={({ target: { value } }) => onChange({ defaults: { condition: value as Settings["defaults"]["condition"] } })}>
        {(vocabulary?.conditions ?? [{ id: defaults.condition, label: defaults.condition }]).map(({ id, label }) => <option key={id} value={id}>{label}</option>)}
      </Select>
      <Select label="Language" value={language} onChange={({ target: { value } }) => onChange({ defaults: { language: value }, ...(same.language !== null && { same_for_all: { language: value } }) })}>
        {(vocabulary?.languages ?? [{ id: language, label: language }]).map(({ id, label }) => <option key={id} value={id}>{label}</option>)}
      </Select>
      <CheckBox label="All cards are in this language" checked={same.language !== null} onChange={({ target }) => onChange({ same_for_all: { language: target.checked ? language : null } })} />
      <Select label="Edition" value={`${saidIn(same)}`} onChange={({ target: { value } }) => onChange({ same_for_all: editionSaid(value === "true" ? true : value === "false" ? false : (value as "ask" | "mixed")) })}>
        {(Object.keys(EDITIONS) as `${EditionSaid}`[]).map((said) => <option key={said} value={said}>{EDITIONS[said]}</option>)}
      </Select>
      <NextSlot slot={slot} onChange={onChange} />
    </div>
  );
}
