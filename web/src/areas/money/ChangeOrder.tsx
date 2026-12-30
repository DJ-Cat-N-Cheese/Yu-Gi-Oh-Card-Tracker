import { useQuery } from "@tanstack/react-query";
import { useId, useState } from "react";

import { useOpenLibrary } from "../../data/openLibrary";
import { today } from "../../data/money";
import { cardPicture } from "../../data/addresses";
import { codeOnCard } from "../../data/setCodes";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { Flag } from "../../ui/Flag";
import { Loading } from "../../ui/Loading";
import { Note } from "../../ui/Note";
import { AdditionForm, Changeable, type Item, itemName, LineForm, MoneyForm, Sums, wasOrdered } from "../../ui/OrderChange";
import { List, Row, Thumb } from "../../ui/Row";
import { useAfterPress } from "../../ui/useAfterPress";
import { type EntryDetail, type EntryLine, orderPreviewQuery, reasonOf, useChangeOrder } from "./data";
import { MoneyNotSaved } from "./MoneyNotSaved";
import { changesOf, lineOf, stillThere, type Wanted, wantedWords } from "./orderChanges";
import { useEntryPicture } from "./useEntryPicture";
import { amount, centsOf, dayWords, lineWords, number, some, textOf } from "./words";

const MONEY = { tip: "Tip", refund: "Refund", other: "Other costs" } as const;

/** What the seller wrote after the order was placed: everything together is one change with one undo. */
export function ChangeOrder({ open, entry, onClose }: { open: boolean; entry: EntryDetail; onClose: () => void }) {
  return open ? <Window entry={entry} onClose={onClose} /> : null;
}

/** Which form is open: that of a line, or that of something in the list of changes, or a new one. */
type Asks = { line: string } | { add: number | null } | { money: number | null };

function Window({ entry, onClose }: { entry: EntryDetail; onClose: () => void }) {
  const form = useId();
  const { library } = useOpenLibrary();
  const [wanted, setWanted] = useState<Wanted[]>([]);
  const [answers, setAnswers] = useState<Record<string, string>>({});
  const [asks, setAsks] = useState<Asks>();
  const changes = changesOf(wanted, entry.line_list);
  const { data, error: failure, isPending: isAsking, refetch } = useQuery(orderPreviewQuery(entry.id, { changes, answers }));
  // With the sums the window grows, and its buttons move.
  const { preview, error, isPending } = useAfterPress({ preview: data, error: failure, isPending: isAsking }, JSON.stringify([changes, answers]));
  const save = useChangeOrder(entry, onClose);
  const { currency } = entry;
  const back = () => setAsks(undefined);
  const put = (at: number | null, one?: Wanted) => {
    setWanted((before) => (at === null ? [...before, ...(one ? [one] : [])] : before.flatMap((old, index) => (index !== at ? [old] : one ? [one] : []))));
    setAnswers({}); // the questions are counted by the changes
    save.dismiss();
    back();
  };
  const ofLine = (id: string) => {
    const at = wanted.findIndex((one) => "line" in one && one.line === id);
    return at < 0 ? null : at;
  };

  if (asks) {
    const at = "line" in asks ? ofLine(asks.line) : "add" in asks ? asks.add : asks.money;
    const now = at === null ? undefined : wanted[at];
    const line = "line" in asks ? entry.line_list.find(({ id }) => id === asks.line) : undefined;
    const props = { id: form, library, currency };
    const before = now && "money" in now ? now.money : undefined;
    const paid = centsOf(preview?.paid ?? paidOf(entry)) ?? null;
    return (
      <Dialog
        open onClose={back} title={"line" in asks ? (line ? lineWords(line).name : "Line") : "add" in asks ? "Add an item" : "Tip or refund"}
        actions={<>
          {now && <Button look="quiet" onClick={() => put(at)}>{"line" in asks ? "As it was" : "Take it out"}</Button>}
          <Button onClick={back}>Back</Button><Button look="main" type="submit" form={form}>{now || line ? "Done" : "Add"}</Button>
        </>}
      >
        {"line" in asks ? (line ? (
          <LineForm {...props} line={lineOf(line, entry.currency)} before={now && "line" in now ? now.change : undefined} ordered={entry.date} day={today()} onNothing={back} onDone={(change) => put(at, { line: line.id, change })} />
        ) : <Note kind="warn">This line is not in the order any more.</Note>)
          : "add" in asks ? <AdditionForm {...props} before={now && "add" in now ? now.add : undefined} onDone={(add) => put(at, { add })} />
            : (
              <MoneyForm
                {...props} before={before} ordered={entry.date} day={today()} onDone={(money) => put(at, { money })}
                paid={paid === null || !before ? paid : paid + (before.kind === "refund" ? before.cents : -before.cents)}
                lines={entry.line_list.filter((one) => one.amount !== null && stillThere(one) > 0).map((one) => ({ id: one.id, label: [lineWords(one).name, lineWords(one).code].filter(Boolean).join(", ") }))}
              />
            )}
      </Dialog>
    );
  }
  // While it is asked again, because something was saved elsewhere, the preview somebody looks at stays, and Save with it:
  // the server saves only what this preview showed.
  const questions = preview?.questions ?? [];
  const words = [...new Set(preview?.steps.flatMap((step) => step.words) ?? [])];
  // As long as nobody knows whether it was saved, only "Try again" is left: a new preview would put it on top of itself.
  const token = error || save.problem?.saved === "unknown" ? null : preview?.token;
  return (
    <Dialog
      open onClose={onClose} title="Change order"
      actions={<>
        <Button onClick={onClose}>Cancel</Button>
        <Button look="main" busy={save.busy} disabled={!token} onClick={() => token && save.run({ changes, answers, token })}>{wanted.length > 0 ? `Save ${some(wanted.length, "change")}` : "Save"}</Button>
      </>}
    >
      <div className="money-form">
        {questions.map((question) => (
          <Note key={question.id} kind="warn">
            <b>{question.words}</b>
            <span className="money-answers">{question.choices.map((choice) => <Button key={choice.id} small onClick={() => setAnswers({ ...answers, [question.id]: choice.id })}>{choice.words}</Button>)}</span>
          </Note>
        ))}
        {error && <Note kind="bad" action={<Button small onClick={() => void refetch()}>Try again</Button>}>{reasonOf(error)}</Note>}
        <MoneyNotSaved change={save} onClose={onClose} />
        <List label="Items">
          {entry.line_list.map((line) => {
            const at = ofLine(line.id);
            const now = at === null ? undefined : wanted[at];
            return <LineRow key={line.id} line={line} currency={currency} change={now && "line" in now ? now.change : undefined} onOpen={() => setAsks({ line: line.id })} />;
          })}
          {wanted.map((one, at) => ("add" in one ? (
            <Row
              // oxlint-disable-next-line react/no-array-index-key -- two gifts can be equal
              key={`add ${at}`} title={<Name name={itemName(one.add.item)} count={one.add.copies} />} detail={<span className="money-detail"><Facts item={one.add.item} /><span className="order-why">{["Added", one.add.note].filter(Boolean).join(". ")}</span></span>}
              before={<Thumb picture={one.add.item.printing ? cardPicture(one.add.item.printing.image_id ?? one.add.item.printing.card_id) : undefined} icon={one.add.item.kind === "card" ? "cards" : one.add.item.kind === "sealed" ? "sealed" : "tag"} />}
              figure={one.add.each === null ? "not known" : amount(textOf(one.add.each * one.add.copies), currency)} actions={<Changeable />} onOpen={() => setAsks({ add: at })}
            />
          ) : "money" in one ? (
            <Row
              // oxlint-disable-next-line react/no-array-index-key -- two tips can be equal
              key={`money ${at}`} title={MONEY[one.money.kind]} before={<Thumb icon="value" />} actions={<Changeable />} onOpen={() => setAsks({ money: at })}
              detail={[dayWords(one.money.day), one.money.line ? `for ${lineWords(entry.line_list.find(({ id }) => id === one.money.line) ?? { item: null, label: "" }).name}` : "for the whole order", one.money.note].filter(Boolean).join(", ")}
              figure={amount(textOf(one.money.kind === "refund" ? -one.money.cents : one.money.cents), currency)}
            />
          ) : null))}
        </List>
        <div className="money-flush money-buttons"><Button look="quiet" small onClick={() => setAsks({ add: null })}>Add an item</Button><Button look="quiet" small onClick={() => setAsks({ money: null })}>Tip or refund</Button></div>
        {wanted.length > 0 && isPending && <Loading lines={2} label="Looking what changes" />}
        {wanted.length > 0 && !error && preview && questions.length === 0 && (
          <div className="money-outcome">
            <Sums
              currency={currency} document={centsOf(preview.original_total) ?? null} documentLabel={entry.documents.length > 0 ? "On the PDF" : "As ordered"}
              before={centsOf(paidOf(entry)) ?? null} now={centsOf(preview.paid) ?? null}
            />
            <ul className="money-bullets">{words.map((one) => <li key={one}>{one}</li>)}{preview.warnings.map((one) => <li key={one} className="money-look">{one}</li>)}</ul>
          </div>
        )}
      </div>
    </Dialog>
  );
}

/** What was paid for it, less what came back. */
export const paidOf = ({ total, refunded }: Pick<EntryDetail, "total" | "refunded">): string | null => (total === null || refunded === null ? null : textOf(centsOf(total)! - centsOf(refunded)!));

const Name = ({ name, count }: { name: string; count: number }) => <>{name}{count > 1 && <span className="money-times"> ×{number(count)}</span>}</>;

function Facts({ item: { language, printing } }: { item: Item }) {
  const { library } = useOpenLibrary();
  const code = printing && (library ? codeOnCard(printing.set_code, language, library.vocabulary.regions) : printing.set_code);
  return <>{language && <><Flag language={language} /> </>}{[code, printing?.rarity].filter(Boolean).join(", ")}</>;
}

function LineRow({ line, currency, change, onOpen }: { line: EntryLine; currency: string; change: Extract<Wanted, { line: string }>["change"] | undefined; onOpen: () => void }) {
  const old = useEntryPicture(line.item, line.image_id);
  const now = lineOf(line, currency);
  const there = stillThere(line);
  const whole = change !== undefined && change.copies === there;
  const item = (whole && change.item) || now.item;
  const picture = whole && change.item?.printing ? cardPicture(change.item.printing.image_id ?? change.item.printing.card_id) : old.picture;
  const isGone = there === 0 || (whole && change.what === "gone");
  const cents = whole && change.each !== undefined ? change.each * change.copies : now.all;
  const figure = cents === null ? amount(line.amount, currency) : amount(textOf(cents), currency);
  const name = <Name name={itemName(item)} count={there || line.quantity} />;
  return (
    <Row
      before={<span className={isGone ? "order-gone" : undefined}><Thumb picture={picture} icon={old.icon} /></span>} title={isGone ? wasOrdered(name) : name}
      detail={<span className="money-detail"><Facts item={item} />{there === 0 ? <span className="order-why">Missing</span> : change && <span className="order-why">{wantedWords(line, change, currency)}</span>}</span>}
      figure={isGone ? wasOrdered(figure) : figure} {...(there > 0 && { actions: <Changeable />, onOpen })}
    />
  );
}
