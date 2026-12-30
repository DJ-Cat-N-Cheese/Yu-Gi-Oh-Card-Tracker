import "./import.css";

import { useIsMutating, useQuery } from "@tanstack/react-query";
import { type ReactNode, useRef, useState } from "react";
import { useNavigate } from "react-router";

import type { Library } from "../../data/library";
import { longDate } from "../../data/money";
import { collectionName } from "../../data/openCollection";
import { timeWords } from "../../data/text";
import { Button, ButtonLink } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { Fold } from "../../ui/Fold";
import { Note } from "../../ui/Note";
import { LoadingRows } from "../../ui/Loading";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Page } from "../../ui/Page";
import { say } from "../../ui/say";
import { useArrived } from "../../ui/useArrived";
import { countQuery, type Draft, type Kind, saveOpenLines, useAddDates, useDiscard, useDraftChange, useSaveImport, useUndoImport } from "./data";
import { OrderArrival, OrderDetails, OrderKind, OrderNumber, SaveTo, Target, useTargetOf } from "./Options";
import { amountName, OrderExtras } from "./OrderChanges";
import { Rows } from "./Rows";
import { SaveButton, SaveNotes } from "./SaveImport";
import { WithDraft } from "./useDraft";
import { AGAIN, amount, isOrder, KINDS, number, readWords, SEPARATORS, some, stepWords, titleOf, viewRows } from "./words";

/** One import before it is saved, and what became of it afterwards. */
export function Component() {
  return (
    <WithDraft title="Import">
      {(draft, library) => <Import key={draft.id} draft={draft} library={library} />}
    </WithDraft>
  );
}

type Props = { draft: Draft; library: Library | undefined };
type WithSave = Props & { save: ReturnType<typeof useSaveImport> };

/** Keeps the save while the page changes: if its answer was lost, the page may hear from elsewhere that the import is saved. */
function Import(props: Props) {
  const save = useSaveImport(props.draft.id, () => undefined);
  const Shown = props.draft.state === "committed" ? Done : isOrder(props.draft) ? OrderPage : FilePage;
  return <Shown {...props} save={save} />;
}

/** A fact and its figure. */
function Facts({ label, facts }: { label: string; facts: readonly (readonly [string, ReactNode] | false)[] }) {
  return <dl className="import-facts" aria-label={label}>{facts.filter((fact) => fact !== false).map(([name, value]) => <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}</dl>;
}

function FilePage({ draft, library, save }: WithSave) {
  const { counts, saves, preview, csv, source, new_storages: storages } = draft;
  const open = openRows(draft);
  const { data: noted = 0, isPending } = useQuery(countQuery(draft.id, "noted"));
  const arrived = useArrived(isPending);
  const saved = counts.saved ?? 0;
  const title = titleOf(draft);
  const kind = KINDS[source.kind as Kind];
  const intro = [kind !== title && kind, some(draft.rows, "row"), csv && `separated by ${(SEPARATORS[csv.separator] ?? csv.separator).toLowerCase()}`].filter(Boolean).join(", ");
  if (!arrived) return <Page title={title} intro={intro}><LoadingRows label="Loading the import" /></Page>;
  return (
    <Page title={title} intro={intro}>
      <div className="import-page">
        <div className="import-main">
          <Earlier draft={draft} />
          {draft.price_note && <Note kind="warn" action={csv && draft.state === "ready" && saved === 0 && <ButtonLink small to={`/import/${draft.id}/columns`}>Choose the column</ButtonLink>}>{draft.price_note}</Note>}
          {draft.state === "needs_columns" ? (
            <Note kind="warn" action={<ButtonLink small to={`/import/${draft.id}/columns`}>Choose the columns</ButtonLink>}>The columns of this file are not known.</Note>
          ) : <>
            {saved > 0 && <SavedPart draft={draft} saved={saved} />}
            <Note kind={open > 0 ? "warn" : "good"} action={open > 0 && <ButtonLink small to={`/import/${draft.id}/rows?part=${(counts.needs_decision ?? 0) > 0 ? "decide" : "unread"}`}>Show {open === 1 ? "it" : `these ${number(open)}`}</ButtonLink>}>{readWords(draft)}</Note>
            {noted > 0 && <Note action={<ButtonLink small to={`/import/${draft.id}/rows?part=check`}>Check</ButtonLink>}>{some(noted, "row")} to check: not everything was certain.</Note>}
          </>}
          <Target draft={draft} library={library} />
          {csv && draft.state === "ready" && saved === 0 && (
            <div className="import-line"><span>Columns<small>{Object.keys(csv.column_map ?? {}).length} of {(csv.headers ?? []).length} used</small></span><ButtonLink small to={`/import/${draft.id}/columns`}>Check the columns</ButtonLink></div>
          )}
          <SaveTo draft={draft} library={library} />
          <Remarks draft={draft} />
          <OpenLines draft={draft} />
        </div>
        <section className="import-aside" aria-label="Before you save">
          <h2>Before you save</h2>
          <Facts label="Before you save" facts={[
            ["Copies now", number(preview.before)],
            ["Copies after", number(preview.after)],
            storages.length > 0 && [storages.length === 1 ? "New storage" : "New storages", storages.length > 3 ? number(storages.length) : storages.join(", ")],
            saves.sealed > 0 && ["Sealed products", number(saves.sealed)],
            saves.expected > 0 && ["On the way", number(saves.expected)],
            saves.prices > 0 && (draft.options.mode === "replace" ? ["Entries with other values", number(saves.prices)] : saves.new_prices > 0 ? ["Cards that get a price", number(saves.new_prices)] : ["Dates", "filled in"]),
            saves.open_rows > 0 && !draft.block_reason && ["Stay here, undecided", some(saves.open_rows, "row")],
            saves.left_out > 0 && ["Left out", <ButtonLink key="left" look="quiet" small to={`/import/${draft.id}/rows?part=left`}>{some(saves.left_out, "row")}</ButtonLink>],
          ]} />
          <SaveNotes draft={draft} save={save} />
          <div className="import-buttons">
            <SaveButton draft={draft} save={save} />
            {draft.state === "ready" && <ButtonLink to={`/import/${draft.id}/rows`}>{viewRows(draft.rows)}</ButtonLink>}
            <Discard draft={draft} />
          </div>
        </section>
      </div>
    </Page>
  );
}

function OrderPage({ draft, library, save }: WithSave) {
  const into = useTargetOf(draft.options.collection);
  const { order, money } = draft;
  const sum = (value: string) => amount(value, money.currency);
  const lost = Number(money.not_received) > 0;
  const isChanged = money.ordered_total !== null ? money.paid !== money.ordered_total : order.amounts.length > 0 || Number(money.refunded) > 0;
  const hasNews = order.duplicate_of !== null && Object.keys(order.new_dates).length > 0 && draft.options.record_purchase; // only its dates are added
  // An order that is recorded already adds nothing, so nothing is asked about its rows, its place or its money.
  const isKnown = draft.state === "ready" && order.duplicate_of !== null && draft.options.record_purchase;
  const aside = useRef<HTMLElement>(null);
  const where = useRef<HTMLDivElement>(null);
  const goToReason = () => {
    const field = into ? null : where.current?.querySelector("select");
    (field ?? aside.current)?.scrollIntoView({ block: field ? "center" : "start" });
    (field ?? aside.current)?.focus({ preventScroll: true });
  };
  return (
    <Page title={titleOf(draft)} intro={[order.seller, order.date && longDate(order.date)].filter(Boolean).join(", ")}>
      <div className="import-page">
        <div className="import-main">
          <Earlier draft={draft} />
          {!isKnown && <KnownAgain draft={draft} />}
          <OrderNumber draft={draft} />
          {draft.state === "ready" && !isKnown && !hasNews && <><OrderKind draft={draft} /><OrderExtras draft={draft} library={library} /></>}
          {isKnown ? <div><ButtonLink to={`/import/${draft.id}/rows`}>{viewRows(draft.rows)}</ButtonLink></div> : <Rows draft={draft} library={library} />}
        </div>
        <section className="import-aside" aria-label="Order" ref={aside} tabIndex={-1}>
          <h2>Order</h2>
          <Facts label="Order" facts={[
            ...stepWords(order.moments),
            Boolean(order.moments.tracking) && ["Tracking", order.moments.tracking],
            ["Items", sum(money.articles)],
            ["Postage and fees", sum(money.extras)],
            ...order.amounts.filter(({ kind }) => kind !== "refund").map((one) => [`${amountName(one)}${one.date ? `, ${longDate(one.date)}` : ""}`, sum(one.amount)] as const),
            Number(money.refunded) > 0 && ["Money back", sum(`-${money.refunded}`)],
            [isChanged ? "You paid" : "Total", <b key="paid">{sum(money.paid)}</b>],
            isChanged && money.ordered_total !== null && ["On the order", sum(money.ordered_total)],
            money.rows_without_price > 0 && ["Without a price", some(money.rows_without_price, "row")],
          ]} />
          {order.adds_up === false && <Sums draft={draft} />}
          {draft.block_reason && (order.duplicate_of && draft.options.record_purchase ? <Duplicate draft={draft} /> : draft.block_code === "again" && <Again draft={draft} />)}
          {draft.options.again && draft.options.mode === "add" && <Note kind="warn">The cards of this order are added, also if they are there already.</Note>}
          {lost && <Note kind="warn">Not received: {sum(money.not_received)} to claim back.</Note>}
          {!isKnown && !hasNews && <OrderArrival draft={draft} />}
          {isKnown ? <NotSavedNote change={save} /> : <SaveNotes draft={draft} save={save} />}
          <div className="import-buttons import-buttons--order"><SaveButton draft={draft} save={save} wide /><Discard draft={draft} /></div>
          {!isKnown && (
            <Fold title={<>Where the cards go<small>{into ? collectionName(into) : "Choose a collection"}</small></>} open={!into}>
              <div className="import-form" ref={where}><Target draft={draft} library={library} /><SaveTo draft={draft} library={library} /></div>
            </Fold>
          )}
          <Fold title={<>Order details<small>Seller, date, postage</small></>} open={!isKnown && (order.unclear.length > 0 || order.date === null)}>
            <OrderDetails draft={draft} />
          </Fold>
          <Remarks draft={draft} />
          {!isKnown && <OpenLines draft={draft} />}
        </section>
        {draft.block_reason && <div className="import-bar import-bar--phone">
          <span>{draft.block_reason}</span>
          <Button small onClick={goToReason}>Go there</Button>
        </div>}
        {!draft.block_reason && <div className="import-bar import-bar--phone">
          <span>{lost ? <><b>{sum(money.not_received)}</b><small>to claim back</small></> : <><b>{sum(money.paid)}</b><small>paid{isChanged && money.ordered_total !== null && `, ${sum(money.ordered_total)} on the order`}</small></>}</span>
          <SaveButton draft={draft} save={save} />
        </div>}
      </div>
    </Page>
  );
}

/** The lines and the totals of the document do not agree; a line that was not read is the likely reason. */
function Sums({ draft: { id, order: { difference }, money, counts } }: { draft: Draft }) {
  const unread = counts.unread ?? 0;
  const off = Number(difference ?? 0);
  const why = unread > 0 ? `${some(unread, "line was", "lines were")} not read, so ${unread === 1 ? "its price is" : "their prices are"} missing.` : off === 0 ? "Not every line has a price." : "Check them.";
  return (
    <Note kind="warn" action={unread > 0 && <ButtonLink small to={`/import/${id}/rows?part=unread`}>Show {unread === 1 ? "it" : "them"}</ButtonLink>}>
      {off !== 0 && `The document says ${amount(`${Math.abs(off)}`, money.currency)} ${off < 0 ? "less" : "more"} than its lines. `}{why}
    </Note>
  );
}

/** The same file a second time would add its cards a second time. */
function Earlier({ draft: { earlier, counts } }: { draft: Draft }) {
  if (!earlier || (counts.saved ?? 0) > 0) return null;
  const when = timeWords(earlier.at);
  return (
    <Note kind={earlier.saved ? "warn" : undefined} action={<ButtonLink small to={`/import/${earlier.id}`}>View it</ButtonLink>}>
      {earlier.saved ? `This file was imported already, ${when}.` : `This file was read before, ${when}, but not imported.`}
    </Note>
  );
}

/** Saved before without its purchase, or its purchase was deleted since. Its cards are added again only if somebody says so. */
function Again({ draft }: { draft: Draft }) {
  const change = useDraftChange(draft.id);
  return (
    <>
      <Note kind="warn" action={<Button small busy={change.busy} onClick={() => change.run({ draft: { options: { again: true } } })}>Add them anyway</Button>}>{AGAIN}, so its cards may be in your collection already. They are not added again.</Note>
      <NotSavedNote change={change} />
    </>
  );
}

/** It was here and was deleted, but its cards stayed. They are taken as there; whoever wants them twice says so. */
function KnownAgain({ draft }: { draft: Draft }) {
  const change = useDraftChange(draft.id);
  const { order: { known_again: text }, options, state } = draft;
  if (!text || state !== "ready") return null;
  const isOpen = options.mode === "add" && !options.again;
  return (
    <>
      <Note kind="warn" action={isOpen && <Button small busy={change.busy} onClick={() => change.run({ draft: { options: { again: true } } })}>Add them again</Button>}>
        {text}{isOpen && " Add them a second time?"}
      </Note>
      <NotSavedNote change={change} />
    </>
  );
}

function Duplicate({ draft }: { draft: Draft }) {
  const change = useDraftChange(draft.id);
  const add = useAddDates(draft.id);
  const news = stepWords(draft.order.new_dates);
  const { duplicate_day: likely, new_dates: { tracking: code, reference } } = draft.order;
  const save = useIsMutating() > 0;
  const other = likely && <Button small look="quiet" busy={change.busy} onClick={() => change.run({ draft: { options: { again: true } } })}>It is another order</Button>;
  if (likely && (reference || news.length > 0 || code)) {
    return (
      <>
        <Note kind="warn" action={<><Button small look="main" busy={add.busy || save} onClick={() => add.run({ revision: draft.revision, base: draft.base })}>Add to that order</Button>{other}</>}>
          This looks like the order of {longDate(likely)}, saved without a number. Add {[reference && "the number", ...news.map(([label, at]) => `${label.toLowerCase()} ${at}`), code && `tracking ${code}`].filter(Boolean).join("; ")}? No card and no cost is added again.
        </Note>
        <NotSavedNote change={add} /><NotSavedNote change={change} />
      </>
    );
  }
  if (news.length > 0 || code) {
    return (
      <>
        <Note kind="warn" action={<Button small look="main" busy={add.busy || save} onClick={() => add.run({ revision: draft.revision, base: draft.base })}>Add {news.length + (code ? 1 : 0) === 1 ? "it" : "them"} to the order</Button>}>
          This order is recorded already. New in this document: {[...news.map(([label, at]) => `${label.toLowerCase()} ${at}`), code && `tracking ${code}`].filter(Boolean).join("; ")}. No card and no cost is added again.
        </Note>
        <NotSavedNote change={add} />
      </>
    );
  }
  const anyway = <Button small look="quiet" busy={change.busy} onClick={() => change.run({ draft: { options: { mode: "add", record_purchase: false, again: true, arrived: true } } })}>Add the cards anyway</Button>;
  return (
    <>
      <Note kind="warn" action={<><Button small busy={change.busy} onClick={() => change.run({ draft: { options: { mode: "prices_only", record_purchase: false, arrived: true } } })}>Only fill in prices</Button>{anyway}</>}>This order is recorded already. It is not added again.</Note>{other}
      <NotSavedNote change={change} />
    </>
  );
}

/** What was noticed while reading, and lines that are no articles. Nothing of a document is left out without a word. */
function Remarks({ draft: { warnings: all, order, price_note: priceNote, ignored_lines: lines } }: { draft: Draft }) {
  const warnings = all.filter((text) => text !== order.known_again && text !== priceNote); // said at the top
  if (warnings.length === 0 && lines.length === 0) return null;
  return (
    <div>
      {warnings.length > 0 && <Fold title={<>Noticed while reading<small>{number(warnings.length)}</small></>}><ul className="import-lines">{warnings.map((text) => <li key={text}>{text}</li>)}</ul></Fold>}
      {lines.length > 0 && <Fold title={<>Lines without an article<small>{number(lines.length)}</small></>}><ul className="import-lines">{[...new Set(lines)].map((text) => <li key={text}>{text}</li>)}</ul></Fold>}
    </div>
  );
}

const openRows = ({ counts }: Draft): number => (counts.needs_decision ?? 0) + (counts.unread ?? 0);

/** What could not be read or decided, with the reasons, to put it right elsewhere. */
function OpenLines({ draft }: { draft: Draft }) {
  if (openRows(draft) === 0) return null;
  return <div><Button look="quiet" onClick={() => void saveOpenLines(draft.id).catch(() => say("The file could not be made. Try again.", { bad: true }))}>Open rows as a file</Button></div>;
}

function SavedPart({ draft, saved }: { draft: Draft; saved: number }) {
  const undo = useUndoImport();
  return (
    <>
      <Note kind="good" action={<Button small busy={undo.busy} onClick={() => undo.run({ id: draft.id, revision: draft.revision, operation: draft.operation_id })}>Undo</Button>}>{some(saved, "row")} {saved === 1 ? "is" : "are"} saved.</Note>
      <NotSavedNote change={undo} />
    </>
  );
}

function Discard({ draft }: { draft: Draft }) {
  const navigate = useNavigate();
  const [asking, setAsking] = useState(false);
  const discard = useDiscard(() => void navigate("/import"));
  return (
    <>
      <Button look="quiet" onClick={() => setAsking(true)}>Discard</Button>
      <Dialog
        open={asking} onClose={() => setAsking(false)} title="Discard this import?"
        actions={<><Button onClick={() => setAsking(false)}>Keep it</Button><Button look="confirm" busy={discard.busy} onClick={() => discard.run({ id: draft.id })}>Discard</Button></>}
      >
        <p>{(draft.counts.saved ?? 0) > 0 ? "What is saved stays in your collection. The open rows go." : "Your collection stays as it is. To import the file later, choose it again."}</p>
        <NotSavedNote change={discard} />
      </Dialog>
    </>
  );
}

function Done({ draft, save }: WithSave) {
  const undo = useUndoImport();
  const saved = draft.counts.saved ?? 0;
  const left = draft.saves.left_out;
  if (draft.dated) {
    return (
      <Page title={titleOf(draft)} intro={[draft.order.seller, draft.order.reference && `order ${draft.order.reference}`].filter(Boolean).join(", ")}>
        <div className="import-start">
          <Note kind="good">Added to the order. Its cards and costs stay as they were.</Note>
          <NotSavedNote change={undo} />
          <div className="import-buttons">
            <ButtonLink look="main" to={`/money/purchases/${draft.dated}`}>Show the order</ButtonLink>
            <Button busy={undo.busy} onClick={() => undo.run({ id: draft.id, revision: draft.revision, operation: draft.operation_id })}>Undo</Button>
            <ButtonLink look="quiet" to="/import">Import another</ButtonLink>
          </div>
        </div>
      </Page>
    );
  }
  return (
    <Page title={titleOf(draft)} intro={[isOrder(draft) && draft.order.seller, isOrder(draft) && draft.order.reference && `order ${draft.order.reference}`].filter(Boolean).join(", ")}>
      <div className="import-start">
        <Note kind="good">Imported: {some(saved, "row")}{draft.options.collection && ` to ${collectionName(draft.options.collection)}`}.{left > 0 && ` ${some(left, "row")} left out.`}</Note>
        <NotSavedNote change={save} />
        <NotSavedNote change={undo} />
        <div className="import-buttons">
          <ButtonLink look="main" to="/cards">Show the cards</ButtonLink>
          <ButtonLink to={`/import/${draft.id}/rows`}>{viewRows(draft.rows)}</ButtonLink>
          <Button busy={undo.busy} onClick={() => undo.run({ id: draft.id, revision: draft.revision, operation: draft.operation_id })}>Undo import</Button>
          <ButtonLink look="quiet" to="/import">Import another</ButtonLink>
        </div>
      </div>
    </Page>
  );
}
