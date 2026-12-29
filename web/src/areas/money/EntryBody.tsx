import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";

import { rateText, signOf } from "../../data/currency";
import { money } from "../../data/money";
import { collectionName } from "../../data/openCollection";
import { useOpenLibrary } from "../../data/openLibrary";
import { codeOnCard } from "../../data/setCodes";
import { Button } from "../../ui/Button";
import { Flag } from "../../ui/Flag";
import { Fold } from "../../ui/Fold";
import { Loading } from "../../ui/Loading";
import { Link } from "../../ui/Link";
import { MenuButton, type MenuEntry } from "../../ui/Menu";
import { Note } from "../../ui/Note";
import { wasOrdered } from "../../ui/OrderChange";
import { List, Row, Thumb } from "../../ui/Row";
import { say } from "../../ui/say";
import { isListed, RATE_SOURCE } from "../../ui/useRate";
import { ChangeOrder, paidOf } from "./ChangeOrder";
import { documentAddress, type EntryDetail, type EntryLine, entryQuery, GONE, isGone, reasonOf, useRemove } from "./data";
import { EntryForm } from "./EntryForm";
import { lineChanges } from "./orderChanges";
import { MoneyNotSaved } from "./MoneyNotSaved";
import { Arrived, Remove, Report } from "./Questions";
import { RefundButtons } from "./Refund";
import { Steps } from "./Steps";
import { useEntryPicture } from "./useEntryPicture";
import { amount, centsOf, copies, dayWords, isZero, lineWords, lookOf, number, REASONS, signed, some, textOf } from "./words";

const FIRST = 4;

/** Everything about one entry: in the list, and on its own page. */
export function EntryBody({ id, onGone, onForm }: { id: string; onGone: () => void; onForm?: (open: boolean) => void }) {
  const { data, error, refetch } = useQuery(entryQuery(id));
  if (data) return <Shown entry={data} gone={isGone(error)} onGone={onGone} onForm={onForm} />;
  if (error) return <Note kind="bad" action={<Button small onClick={() => void refetch()}>Try again</Button>}>This entry could not be loaded. {reasonOf(error)}</Note>;
  return <Loading lines={3} label="Loading the entry" />;
}

/** `gone`: deleted meanwhile. An open form stays until somebody has read that, with everything typed into it. */
function Shown({ entry, gone, onGone, onForm }: { entry: EntryDetail; gone: boolean; onGone: () => void; onForm: ((open: boolean) => void) | undefined }) {
  const [all, setAll] = useState(false);
  const [asks, setAsks] = useState<"edit" | "remove" | "arrived" | "report" | "change">();
  const hasForm = asks !== undefined;
  useEffect(() => {
    onForm?.(hasForm);
    return () => onForm?.(false);
  }, [hasForm, onForm]);
  const remove = useRemove(entry, onGone);
  const close = () => setAsks(undefined);
  if (gone && asks === undefined) return <Note kind="warn" action={<Button small onClick={onGone}>OK</Button>}>{GONE}</Note>;
  const lines = entry.line_list;
  const shown = all || lines.length <= FIRST + 1 ? lines : lines.slice(0, FIRST);
  const isBuy = entry.type === "buy";
  const isUndone = entry.state === "undone";
  const isChangeable = isBuy && entry.state === "counted" && lines.length > 0;
  const more: MenuEntry[] = [
    ...(isChangeable ? [{ label: "Edit", hint: "Seller, dates, tracking code, prices, notes", icon: "edit", onSelect: () => setAsks("edit") } satisfies MenuEntry] : []),
    ...(entry.documents.length > 1 ? entry.documents.map((name, at): MenuEntry => ({ label: name, icon: "download", onSelect: () => void download(entry.id, at, name) })) : []),
    ...(isChangeable ? [{ label: "Something went wrong", hint: "Missing, lost, damaged", icon: "warning", onSelect: () => setAsks("report") } satisfies MenuEntry] : []),
  ];
  return (
    <div className="money-entry">
      {isUndone && <p className="small">The import of this order was undone. It stays in the list and is marked, but counts nowhere. Its cards are not in your collection.</p>}
      {entry.state === "no_date" && <p className="small">{entry.date === null ? "Without a date" : "Without its items"} this order counts nowhere. Edit adds what is missing.</p>}
      {entry.state !== "undone" && entry.no_rate && <p className="small">Without an exchange rate it is not in Profit and loss. Edit adds it.</p>}
      {entry.taken_out > 0 && <p className="small">{copies(entry.taken_out)} arrived and {entry.taken_out === 1 ? "was" : "were"} taken out of the collection again. The order still counts {entry.taken_out === 1 ? "it" : "them"} as received.</p>}
      {lines.length > 0 && <div className="money-lines"><List label="Items">{shown.map((line) => <LineRow key={line.id} line={line} entry={entry} />)}</List></div>}
      {shown.length < lines.length && <div className="money-flush"><Button look="quiet" small onClick={() => setAll(true)}>{some(lines.length - shown.length, "more line")}</Button></div>}
      <Steps entry={entry} />
      <div className="money-foot">
        <Facts entry={entry} />
        <div className="money-buttons">
          {entry.on_the_way > 0 && <Button small onClick={() => setAsks("arrived")}>Arrived</Button>}
          {isChangeable ? <Button small onClick={() => setAsks("change")}>Change order</Button> : !isUndone && <Button small onClick={() => setAsks("edit")}>Edit</Button>}
          {entry.documents.length === 1 && <Button small aria-label={`PDF: ${entry.documents[0]}`} onClick={() => void download(entry.id, 0, entry.documents[0]!)}>PDF</Button>}
          {more.length > 0 && <MenuButton label="More for this entry" entries={more} />}
          <Button small look="danger" busy={remove.busy} onClick={() => (isBuy ? setAsks("remove") : remove.run({ cards: false }))}>Delete</Button>
        </div>
      </div>
      {!isBuy && <MoneyNotSaved change={remove} onClose={onGone} />}
      {entry.note && <p className="money-note">{entry.note}</p>}
      {entry.used_by.length > 0 && (
        <Fold title={`Where these cards went (${number(entry.used_by.length)})`}>
          <List>
            {entry.used_by.map((use) => (
              <Row
                key={use.id}
                title={`${use.type === "sell" ? "Sold" : use.type === "open" ? "Opened" : (REASONS[use.reason ?? ""] ?? "Correction")}: ${use.label || copies(use.copies)}`}
                detail={`${dayWords(use.date)}, ${copies(use.copies)}`}
                to={use.type === "open" ? "/sealed" : `/money/purchases/${use.id}`}
              />
            ))}
          </List>
        </Fold>
      )}
      <EntryForm open={asks === "edit"} entry={entry} onClose={close} />
      {isBuy && <Remove open={asks === "remove"} entry={entry} change={remove} onClose={close} />}
      <Arrived open={asks === "arrived"} entry={entry} onClose={close} />
      <Report open={asks === "report"} entry={entry} onClose={close} />
      <ChangeOrder open={asks === "change"} entry={entry} onClose={close} />
    </div>
  );
}

/** Fetched first: a file that is gone gives a message, not a broken download. Nothing in it runs on this page. */
async function download(id: string, at: number, name: string): Promise<void> {
  try {
    const answer = await fetch(documentAddress(id, at));
    if (!answer.ok) return void say(`${name} could not be opened. ${answer.status === 404 ? "The file is not there any more." : "The server did not send it."}`, { bad: true });
    const link = document.createElement("a");
    link.href = URL.createObjectURL(await answer.blob());
    link.download = name;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 10_000);
  } catch (error) {
    say(`${name} could not be opened. ${reasonOf(error)}`, { bad: true });
  }
}

function LineRow({ line, entry }: { line: EntryLine; entry: EntryDetail }) {
  const { currency, type } = entry;
  const { name, code: listed, rarity, language } = lineWords(line);
  const { library } = useOpenLibrary();
  // The number this card carries: a German copy of an English listing has DE in it.
  const code = library && listed ? codeOnCard(listed, language, library.vocabulary.regions) : listed;
  const { picture, icon } = useEntryPicture(line.item, line.image_id);
  const extras = line.share_of_extras;
  const places = new Set(entry.line_list.map(({ collection }) => collection)).size > 1;
  const look = [
    line.expected > 0 && `${number(line.expected)} on the way`,
    type !== "buy" && line.never_came > 0 && `${number(line.never_came)} not received`,
    line.taken_out > 0 && `${number(line.taken_out)} taken out of the collection again`,
  ].filter(Boolean).join(", ");
  const facts = [
    type === "adjust" && line.reason !== null && REASONS[line.reason],
    type === "buy" && extras !== null && !isZero(extras) && `${Number(extras) > 0 ? "postage and fees" : "discount"} ${money(Math.abs(Number(extras)))}`,
    places && (line.collection ? `in ${collectionName(line.collection)}` : "in no collection"),
  ].filter(Boolean);
  const paid = line.amount === null && type !== "adjust" ? "not known" : line.amount === null || (type === "adjust" && isZero(line.amount)) ? "" : amount(line.amount, currency);
  const isCard = line.item?.kind === "card";
  const nothing = type === "buy" && line.quantity > 0 && line.never_came === line.quantity;
  const title = <>{name}{line.quantity > 1 && <span className="money-times"> ×{number(line.quantity)}</span>}</>;
  return (
    <Row
      before={<span className={nothing ? "order-gone" : undefined}><Thumb picture={picture} icon={icon} /></span>}
      title={nothing ? wasOrdered(title) : title}
      {...(isCard && { to: `/cards/${line.item!.key.split("/")[0]}` })}
      detail={
        <span className="money-detail">
          {language && <><Flag language={language} /> </>}{[code, rarity, ...facts].filter(Boolean).join(", ")}{look && <>{(code || facts.length > 0) && ", "}<span className="money-look">{look}</span></>}
          {(type === "sell" || type === "adjust") && <Origins line={line} />}
          {type === "buy" && lineChanges(line, currency).map((words) => <span key={words} className="order-why">{words}</span>)}
        </span>
      }
      figure={paid && <span className={line.amount === null ? "money-unknown" : undefined}>{nothing ? wasOrdered(paid) : paid}{!nothing && line.quantity > 1 && line.unit_amount !== null && <small>{amount(line.unit_amount, currency)} each</small>}</span>}
      actions={type === "buy" && <span className="money-refund"><RefundButtons line={line} entry={entry} /></span>}
    />
  );
}

const ORIGIN = { buy: "bought", open: "opened", adjust: "taken over" } as const;
/** Which purchase the copies of a sale came from, and what they had cost. */
function Origins({ line }: { line: EntryLine }) {
  const known = line.sources.filter(({ lot_id: lot }) => lot !== null);
  if (known.length === 0) return line.quantity > 0 ? <span className="money-origin">cost not known</span> : null;
  return known.map((source) => (
    <span key={source.lot_id} className="money-origin">
      {source.quantity > 1 && `${number(source.quantity)} `}{ORIGIN[source.origin ?? "buy"]} {source.date ? dayWords(source.date) : ""}{source.quantity > 0 && `, cost ${amount(source.cost)}`}
    </span>
  ));
}

const show = (label: string, value: string | null | undefined, look?: string) => (value ? { label, value, look } : undefined);

function Facts({ entry }: { entry: EntryDetail }) {
  const { currency, type } = entry;
  const part = (label: string, value: string) => (isZero(value) ? undefined : show(label, amount(value, currency)));
  const isSale = type === "sell";
  const origin = isSale || type === "adjust" ? entry.line_list.flatMap(({ sources }) => sources.map(({ entry_id: from }) => from)).find(Boolean) : undefined;
  // A tip or another amount with a day of its own is a fact of its own; the rest stands together.
  const own = entry.extras.filter(({ kind, date }) => kind === "other" && date !== null);
  const others = [
    part("Other costs", textOf((centsOf(entry.other_costs) ?? 0) - own.reduce((sum, one) => sum + centsOf(one.amount)!, 0))!),
    ...own.map((one) => show(`${one.note}, ${dayWords(one.date!)}`, amount(one.amount, currency))),
  ];
  const isPaidLess = type === "buy" && entry.refunded !== null && !isZero(entry.refunded);
  const isChanged = entry.original_total !== null && entry.original_total !== entry.total;
  const facts = [
    (!isZero(entry.postage) || !isZero(entry.fees) || !isZero(entry.discounts) || !isZero(entry.other_costs) || !isZero(entry.postage_received)) && show(isSale ? "Received" : "Items", amount(entry.items, currency)),
    part("Postage from the buyer", entry.postage_received),
    part("Postage", entry.postage), part("Fees", entry.fees), ...others, part("Discount", entry.discounts),
    isPaidLess && show("Money back", amount(`-${entry.refunded}`, currency)),
    (isPaidLess || isChanged) && show("You paid", amount(paidOf(entry), currency)),
    isChanged && show(entry.documents.length > 0 ? "On the PDF" : "As ordered", amount(entry.original_total, currency)),
    entry.stated_total !== null && show("Total you entered", `${amount(entry.stated_total, currency)}, ${signed(entry.stated_difference, currency)} beside the items`),
    currency !== "EUR" && show("Paid in", currency),
    currency !== "EUR" && entry.fx_rate !== null && show(entry.fx_day ? `Rate on ${dayWords(entry.fx_day)}` : "Rate", `1 € = ${rateText(entry.fx_rate)} ${signOf(currency)}${isListed(entry.fx_source) ? `, ${RATE_SOURCE[entry.fx_source]}` : ", entered for this order"}`),
    currency !== "EUR" && entry.fx_rate !== null && show("In euro", amount(entry.total_eur)),
    (isSale || (type === "adjust" && entry.cost !== null && !isZero(entry.cost))) && show("Cost of the cards", amount(entry.cost)),
    (isSale || (type === "adjust" && entry.cost !== null && !isZero(entry.cost))) && show("Result", signed(entry.result), lookOf(entry.result)),
    type !== "buy" && entry.received_on !== null && show("Received", dayWords(entry.received_on)),
    show("Order", entry.reference),
    type === "buy" && entry.collections.length > 0 && show("Into", entry.collections.map(collectionName).join(", ")),
  ].filter((one) => one !== undefined && one !== false && one !== null);
  return (
    <dl className="money-facts">
      {facts.map(({ label, value, look }) => <div key={label}><dt>{label}</dt><dd className={look}>{value}</dd></div>)}
      {entry.seller_id && <div><dt>Seller</dt><dd><Link to={`/money/purchases?seller=${encodeURIComponent(entry.seller_id)}`}>{entry.counterparty}</Link></dd></div>}
      {origin && <div><dt className="sr">Purchase</dt><dd><Link to={`/money/purchases/${origin}`}>The purchase</Link></dd></div>}
    </dl>
  );
}
