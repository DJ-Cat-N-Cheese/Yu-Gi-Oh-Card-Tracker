import "./import.css";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { useNavigate } from "react-router";

import { useFormStart } from "../../data/formStart";
import { Button, ButtonLink } from "../../ui/Button";
import { ChangedMeanwhile } from "../../ui/ChangedMeanwhile";
import { Select } from "../../ui/Field";
import { Fold } from "../../ui/Fold";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Empty, Page } from "../../ui/Page";
import { countQuery, type Draft, useDraftChange } from "./data";
import { WithDraft } from "./useDraft";
import { FIELDS, number, PRESETS, SEPARATORS, some, titleOf } from "./words";

/** Which column of a table holds what. The first lines show at once what a choice means. */
export function Component() {
  return (
    <WithDraft title="Columns">
      {(draft) => draft.csv && draft.state !== "committed" ? <Columns draft={draft} csv={draft.csv} /> : (
        <Page title="Columns"><Empty icon="file" title={draft.csv ? "This import is saved" : "This file has no columns"} action={<ButtonLink look="main" to={`/import/${draft.id}`}>Back to the import</ButtonLink>} /></Page>
      )}
    </WithDraft>
  );
}

/** An empty choice says that the file does not have this field; leaving it out would let the server guess again. */
const mapOf = (csv: Draft["csv"]): Record<string, string> => Object.fromEntries(FIELDS.map(({ id }) => [id, csv?.column_map?.[id] ?? ""]));
const COLUMNS = Object.fromEntries(FIELDS.map(({ id, label }) => [id, [label, (header: string) => header || "Not in the file"] as const]));

function Columns({ draft, csv }: { draft: Draft; csv: NonNullable<Draft["csv"]> }) {
  const navigate = useNavigate();
  const headers = csv.headers ?? [];
  const live = mapOf(csv);
  const [typed, setTyped] = useState(live);
  // What is chosen stays when the file is read another way elsewhere, as long as it still has that column.
  const chosen = Object.fromEntries(Object.entries(typed).map(([id, header]) => [id, header === "" || headers.includes(header) ? header : live[id]!]));
  const form = useFormStart(live, chosen, (put) => setTyped({ ...chosen, ...(put as Record<string, string>) }));
  const { data: edited = 0 } = useQuery(countQuery(draft.id, "edited"));
  const again = useDraftChange(draft.id, (saved) => {
    if (!saved) return;
    setTyped(mapOf(saved.csv)); // read another way, all columns are new
    form.startAnew(mapOf(saved.csv));
  });
  const read = useDraftChange(draft.id, () => void navigate(`/import/${draft.id}`));
  const discard = edited > 0 && { discard_corrections: true };
  const total = csv.total_rows ?? 0;
  const enough = ["name", "set_code", "card_id", "passcode"].some((id) => chosen[id]) || (chosen["set_prefix"] && chosen["card_number"]);
  const select = ({ id, label }: (typeof FIELDS)[number]) => (
    <Select key={id} label={label} value={chosen[id] ?? ""} onChange={({ target }) => setTyped({ ...chosen, [id]: target.value })}>
      <option value="">Not in the file</option>
      {headers.map((header) => <option key={header} value={header}>{header}</option>)}
    </Select>
  );
  const used = FIELDS.filter(({ id }) => chosen[id]);
  // Until the card is named, the file is shown as it is: somebody has to see it to say what its columns are.
  const shown = enough ? used.map(({ id, label }) => ({ id, label, header: chosen[id]! })) : headers.map((header) => ({ id: header, label: header, header }));
  const separator = csv.separator ?? ",";
  return (
    <Page title="Columns" intro={`${titleOf(draft)}, ${some(total, "row")}`}>
      <div className="import-main">
        <div className="import-pair import-how">
          <Select label="Program the file comes from" value={csv.preset ?? "custom"} onChange={({ target }) => again.run({ draft: { csv: { preset: target.value, separator, column_map: {}, discard_corrections: false, ...discard } } })}>
            {Object.entries(PRESETS).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
          </Select>
          <Select label="Between the columns" value={separator} onChange={({ target }) => again.run({ draft: { csv: { separator: target.value, column_map: {}, discard_corrections: false, ...discard } } })}>
            {[...new Set([...Object.keys(SEPARATORS), separator])].map((sign) => <option key={sign} value={sign}>{SEPARATORS[sign] ?? sign}</option>)}
          </Select>
        </div>
        <NotSavedNote change={again} />
        <h2>Which column is what?</h2>
        <div className="import-fields">{FIELDS.filter(({ more }) => !more).map(select)}</div>
        <Fold title={<>More columns<small>{FIELDS.filter(({ id, more }) => more && chosen[id]).length} used</small></>}><div className="import-fields">{FIELDS.filter(({ more }) => more).map(select)}</div></Fold>
        <h2>First rows</h2>
        {/* oxlint-disable-next-line jsx-a11y/no-noninteractive-tabindex -- wider than a phone, so the keyboard has to reach it to scroll */}
        <div className="import-sample" role="region" aria-label="First rows" tabIndex={0}>
          <table>
            <thead><tr>{shown.map(({ id, label }) => <th key={id} scope="col">{label}</th>)}</tr></thead>
            {/* oxlint-disable-next-line react/no-array-index-key -- lines have no name of their own and never move */}
            <tbody>{(csv.sample_rows ?? []).map((line, at) => <tr key={at}>{shown.map(({ id, header }) => <td key={id}>{line[header] || <span className="small">empty</span>}</td>)}</tr>)}</tbody>
          </table>
        </div>
        {edited > 0 && <Note kind="warn">You corrected {edited === 1 ? "1 row" : `${number(edited)} rows`}. Reading the file again takes that back.</Note>}
        {!enough && <Note kind="warn">Say which column holds the name or the set code.</Note>}
        <ChangedMeanwhile form={form} fields={COLUMNS} />
        <NotSavedNote change={read} />
        <div className="import-buttons">
          {enough && <Button look="main" busy={read.busy} onClick={() => {
            if (read.problem?.saved === "unknown") read.again(); // first it has to be known
            else if (form.isClear()) read.run({ draft: { csv: { preset: csv.preset ?? "custom", separator, column_map: chosen, discard_corrections: false, ...discard } }, revision: draft.revision });
          }}>{total === 1 ? "Read the row" : `Read all ${number(total)} rows`}</Button>}
          <ButtonLink to={`/import/${draft.id}`}>Back</ButtonLink>
        </div>
      </div>
    </Page>
  );
}
