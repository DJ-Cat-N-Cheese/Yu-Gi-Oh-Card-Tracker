import { useState } from "react";

import { collectionName } from "../../data/openCollection";
import { Button } from "../../ui/Button";
import { Chips, FilterChip } from "../../ui/Chip";
import { StoragePlace } from "../../ui/CopyMarks";
import { Dialog } from "../../ui/Dialog";
import { Select } from "../../ui/Field";
import type { Settings, SettingsChange } from "./data";
import type { Target } from "./useTarget";

interface NewCardsProps {
  settings: Settings;
  target: Target;
  onChange: (change: SettingsChange) => void;
}

/** Where the scanned cards go and how they are saved, always in view, with everything the owner said about all of them. */
export function NewCards({ settings, target, onChange }: NewCardsProps) {
  const [open, setOpen] = useState(false);
  const { defaults, same_for_all: same } = settings;
  const { vocabulary } = target.library ?? {};
  const condition = vocabulary?.conditions.find(({ id }) => id === defaults.condition)?.label ?? defaults.condition;
  const language = same.language && (vocabulary?.languages.find(({ id }) => id === same.language)?.label ?? same.language);
  const ask = () => setOpen(true);
  return (
    <div className="scan-new">
      <span className="small">New in</span> <b>{target.name || "no collection"}</b>
      <span>{condition}</span>
      {defaults.storage && <StoragePlace traits={{ language: { id: "", label: "" }, condition: { id: "", label: "", short: "" }, firstEdition: false, storage: defaults.storage }} />}
      {(language || same.first_edition !== null) && (
        <Chips label="Said for all cards here">
          {language && <FilterChip label="Language" value={`All ${language}`} onOpen={ask} onClear={() => onChange({ same_for_all: { language: null } })} />}
          {same.first_edition !== null && (
            <FilterChip label="Edition" value={same.first_edition ? "Mostly 1st Edition" : "Mostly Unlimited"} onOpen={ask} onClear={() => onChange({ same_for_all: { first_edition: null } })} />
          )}
        </Chips>
      )}
      <Button small aria-haspopup="dialog" onClick={ask}>Change</Button>
      <Dialog open={open} onClose={() => setOpen(false)} title="New cards" actions={<Button look="main" onClick={() => setOpen(false)}>Done</Button>}>
        <NewCardsForm settings={settings} target={target} onChange={onChange} />
      </Dialog>
    </div>
  );
}

function NewCardsForm({ settings: { defaults, same_for_all: same }, target: { file, files, library }, onChange }: NewCardsProps) {
  const { vocabulary, storages = [] } = library ?? {};
  const known = storages.some(({ name }) => name === defaults.storage);
  return (
    <div className="scan-form">
      <Select label="Collection" value={file ?? ""} onChange={({ target: { value } }) => onChange({ collection: value, defaults: { storage: null } })}>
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
      <h3>For all cards here</h3>
      <p className="small">The language counts where the scanner cannot read it. The edition comes first in Review. Off again after saving.</p>
      <Select label="Edition" value={same.first_edition === null ? "" : same.first_edition ? "first" : "unlimited"} onChange={({ target: { value } }) => onChange({ same_for_all: { first_edition: value ? value === "first" : null } })}>
        <option value="">Read from each card</option>
        <option value="first">1st Edition</option>
        <option value="unlimited">Unlimited</option>
      </Select>
      <Select label="Language" value={same.language ?? ""} onChange={({ target: { value } }) => onChange({ same_for_all: { language: value || null } })}>
        <option value="">Read from each card</option>
        {(vocabulary?.languages ?? []).map(({ id, label }) => <option key={id} value={id}>{label}</option>)}
      </Select>
    </div>
  );
}
