import "../../ui/Table.css";
import "./money.css";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { api, take } from "../../api/client";
import { useChange } from "../../data/change";
import { timeWords } from "../../data/text";
import { Button, ButtonLink } from "../../ui/Button";
import { CheckBox, RadioList, Select } from "../../ui/Field";
import { Fold } from "../../ui/Fold";
import { Loading } from "../../ui/Loading";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Empty, Page } from "../../ui/Page";
import { say } from "../../ui/say";
import { useArrived } from "../../ui/useArrived";
import { Banners } from "./Banners";
import { balanceQuery, pendingQuery, reasonOf, type RepairChoice, repairQuery, type Schemas, statusQuery } from "./data";
import { amount, copies, isZero, some } from "./words";

const EVERYTHING = ["purchases", "sealed", "collections"] as const;

/** Whether purchases and sales are complete, and how to put them right. */
export function Component() {
  const { data, error, refetch } = useQuery(statusQuery);
  const arrived = useArrived(useQuery(pendingQuery).isPending); // the banners stand above the buttons
  return (
    <Page title="Check purchases and sales" intro="Whether every entry is there and every cent is accounted for." actions={<ButtonLink to="/settings">Backup</ButtonLink>}>
      <Banners hasCheck />
      {error && !data ? <Empty icon="warning" title="The check could not be loaded" action={<Button look="main" onClick={() => void refetch()}>Try again</Button>}>Nothing is lost. {reasonOf(error)}</Empty>
        : !data || !arrived ? <Loading lines={4} label="Checking" />
          : data.state === "damaged" ? <Damaged /> : data.state === "missing_entries" ? <Missing status={data} /> : data.state === "ok" ? <Balance entries={data.entries} /> : null}
    </Page>
  );
}

function Balance({ entries }: { entries: number }) {
  const { data, error, refetch } = useQuery(balanceQuery);
  if (!data) return error ? <Note kind="bad" action={<Button small onClick={() => void refetch()}>Try again</Button>}>The balance could not be loaded. {reasonOf(error)}</Note> : <Loading lines={6} label="Loading the balance" />;
  const right = isZero(data.difference);
  const parts: [string, string][] = [
    ["In your collection and sealed products", data.in_stock], ["On the way", data.on_the_way], ["Sold", data.sold], ["Lost, given away or never arrived", data.lost], ["Paid back", data.refunded],
    ["In closed packs", data.unopened_packs], ["In cards of openings that are not recorded", data.unrecorded_cards], ["Opened products without a pack size", data.not_shared], ["Postage and fees waiting for a price", data.not_spread],
  ];
  return (
    <div className="money-check">
      <Note kind={right ? "good" : "bad"}>{right ? <><b>Everything adds up.</b> {some(entries, "entry", "entries")}, all readable.</> : <><b>{amount(data.difference)} cannot be explained.</b> Make a backup before you go on, and report it.</>}</Note>
      <table className="money-table">
        <thead><tr><th scope="col">Where the costs are</th><th scope="col" className="num">Euro</th></tr></thead>
        <tbody>{parts.filter(([, value]) => !isZero(value)).map(([label, value]) => <tr key={label}><th scope="row">{label}</th><td className="num">{amount(value)}</td></tr>)}</tbody>
        <tfoot><tr><th scope="row">Paid in all</th><td className="num">{amount(data.acquired)}</td></tr></tfoot>
      </table>
      {!isZero(data.discounts_waiting) && <p className="small">Discounts of {amount(data.discounts_waiting.replace("-", ""))} wait for a missing price and are not in it.</p>}
      {data.unknown_cost_copies > 0 && <p className="small">{copies(data.unknown_cost_copies)} {data.unknown_cost_copies === 1 ? "has no known cost and is" : "have no known cost and are"} not in it.</p>}
    </div>
  );
}

function Entries({ lines }: { lines: readonly Schemas["RepairLineOut"][] }) {
  return <ul className="money-bullets">{lines.map((line) => <li key={`${line.seq} ${line.operation_id}`}>{line.summary}<small>{line.at && timeWords(line.at)}{line.note && `. ${line.note}`}</small></li>)}</ul>;
}

/** The file is fine, but shorter than the history says. Bring them back, or go on without them. */
function Missing({ status }: { status: Schemas["LedgerStatus"] }) {
  const client = useQueryClient();
  const accept = useChange({
    send: ({ token }: { token: string }) => take(api.POST("/api/v1/ledger/missing/accept", { body: { token } })),
    refreshes: EVERYTHING,
    onSaved: () => say("Left out. The history still has them."),
  });
  const { data, error, isPending } = useQuery(repairQuery({ mode: "restore", include_later: true, choose: [] }));
  const bring = useRepair(() => {
    say(`${some(status.missing.length, "entry", "entries")} brought back`);
    void client.invalidateQueries({ queryKey: ["purchases"] });
  });
  if (isPending) return <Loading lines={4} label="Checking" />; // what it finds stands above the buttons
  const canBring = data?.can_save === true && !data.needs_acceptance;
  return (
    <div className="money-check">
      <Entries lines={status.missing} />
      {error && <Note kind="bad">They cannot be brought back now. {reasonOf(error)}</Note>}
      {data?.problems.map((problem) => <Note key={problem} kind="warn">{problem}</Note>)}
      <div className="money-buttons">
        <Button busy={accept.busy} onClick={() => accept.run({ token: status.missing_token ?? "" })}>Leave them out</Button>
        {canBring && <Button look="main" busy={bring.busy} onClick={() => bring.run({ mode: "restore", include_later: true, choose: [], token: data.token, accept_lost: false })}>Bring them back</Button>}
      </div>
      <NotSavedNote change={accept} />
      <NotSavedNote change={bring} />
    </div>
  );
}

const useRepair = (onDone: () => void) => useChange({
  send: (body: Schemas["RepairInput"]) => take(api.POST("/api/v1/ledger/repair", { body })),
  refreshes: EVERYTHING,
  onSaved: onDone,
});

const STATUS: Record<Schemas["RepairLineOut"]["status"], string> = { restored: "Restored", lost: "Lost", unproven: "Cannot be proven", removed: "Removed", missing: "Missing" };

/** A line of the file cannot be read. The history knows what stood there. */
function Damaged() {
  const [mode, setMode] = useState<RepairChoice["mode"]>("restore");
  const [later, setLater] = useState(false);
  const [picks, setPicks] = useState<Record<number, string>>({});
  const [accepted, setAccepted] = useState(false);
  const [asked, setAsked] = useState(false);
  const choice: RepairChoice = { mode, include_later: later, choose: Object.entries(picks).map(([line, operation]) => `${line}:${operation}`) };
  const { data, error, refetch } = useQuery(repairQuery(choice));
  const change = useRepair(() => say("Purchases and sales repaired"));
  if (!data) return error ? <Note kind="bad" action={<Button small onClick={() => void refetch()}>Try again</Button>}>The repair could not be prepared. {reasonOf(error)}</Note> : <Loading lines={5} label="Preparing the repair" />;
  const open = data.changed.filter(({ candidates }) => candidates.length > 0);
  const save = () => {
    setAsked(true);
    if (data.can_save && (!data.needs_acceptance || accepted)) change.run({ ...choice, token: data.token, accept_lost: accepted });
  };
  return (
    <div className="money-check">
      {data.line !== null && <p>Line {data.line} of the file cannot be read: {data.reason} {some(data.entries_kept, "entry", "entries")} before and after it are fine.</p>}
      <div className="money-choice"><RadioList
        label="How to repair it" value={mode} onChange={(next) => { setMode(next); setAccepted(false); }}
        options={[
          { value: "restore", label: <><b>Bring back what the history knows</b><small>Nothing should be missing afterwards</small></> },
          { value: "cut", label: <><b>Keep only what stands before the damage</b><small>Everything after it is given up</small></> },
        ]}
      /></div>
      {open.map((line) => (
        <Select key={line.seq} label={`Which one is right for line ${line.seq}?`} value={picks[line.seq] ?? ""} onChange={({ target }) => setPicks({ ...picks, [line.seq]: target.value })}>
          <option value="" disabled>Choose the entry</option>
          {line.candidates.map((one) => <option key={one.operation_id} value={one.operation_id}>{one.summary}, {timeWords(one.at)}</option>)}
        </Select>
      ))}
      {data.changed.length > 0 && (
        <Fold title={`What changes (${data.changed.length})`} open>
          <ul className="money-bullets">{data.changed.map((line) => <li key={line.seq}><b>{STATUS[line.status]}:</b> {line.summary || `line ${line.seq}`}<small>{[line.at && timeWords(line.at), line.note].filter(Boolean).join(". ")}</small></li>)}</ul>
        </Fold>
      )}
      {data.missing.length > 0 && (
        <>
          <Fold title={`Later entries that only the history has (${data.missing.length})`}><Entries lines={data.missing} /></Fold>
          <CheckBox label="Bring these back too" checked={later} onChange={({ target }) => setLater(target.checked)} />
        </>
      )}
      {data.problems.map((problem) => <Note key={problem} kind="warn">{problem}</Note>)}
      {data.needs_acceptance && <CheckBox label="I accept that the entries marked as lost, removed or not proven are given up" checked={accepted} onChange={({ target }) => setAccepted(target.checked)} />}
      <p className="small">The damaged file is kept beside the new one.</p>
      {asked && data.needs_acceptance && !accepted && <Note kind="bad">Tick that you accept what is given up.</Note>}
      {asked && !data.can_save && <Note kind="bad">This cannot be saved yet. {data.problems.length === 0 && "Choose the right entry above."}</Note>}
      <div><Button look="main" busy={change.busy} onClick={save}>Repair</Button></div>
      <NotSavedNote change={change} />
    </div>
  );
}
