import "./selection.css";

import { useQuery } from "@tanstack/react-query";
import { type FormEvent, useId, useMemo, useState } from "react";

import { type Batch, MOST_AT_ONCE } from "../../data/batches";
import { changeOperations, codeChanges } from "../../data/changeCopies";
import { keyOf } from "../../data/collectionChange";
import { type Library, traitsOf } from "../../data/library";
import { overviewQuery, rowPicture } from "../../data/rowPicture";
import { Button } from "../../ui/Button";
import { ChangeFields, chosenFields, type FieldChoice, KEEP, NOTHING as LEFT_ALONE } from "../../ui/ChangeFields";
import { CopyMarks, StoragePlace } from "../../ui/CopyMarks";
import { Dialog } from "../../ui/Dialog";
import { counted } from "../../ui/Figures";
import { Note } from "../../ui/Note";
import { RarityStamp } from "../../ui/Rarity";
import { List, Row, Thumb } from "../../ui/Row";
import { Stepper } from "../../ui/Stepper";
import { copiesPicked, type Pick, type Picked, ticked } from "./selection";

interface WindowProps {
  open: boolean;
  library: Library;
  picks: readonly Pick[];
  /** So many of them the page does not show just now. */
  hidden: number;
  onClose: () => void;
}

export function HiddenNote({ hidden, of }: { hidden: number; of: number }) {
  if (hidden === 0) return null;
  return <Note kind="warn">{hidden === of ? (of === 1 ? "It is" : "They are") : `${hidden.toLocaleString("en-US")} of them ${hidden === 1 ? "is" : "are"}`} not in this search.</Note>;
}

/** Another language, condition or edition for what is selected. Nothing is chosen in advance. */
export function ChangeWindow({ open, onClose, onChange, ...rest }: WindowProps & { onChange: (operations: Batch["operations"], text: string) => void }) {
  const form = useId();
  const [choice, setChoice] = useState<FieldChoice>(LEFT_ALONE);
  const [wasOpen, setWasOpen] = useState(open);
  if (open !== wasOpen) {
    setWasOpen(open);
    if (open) setChoice(LEFT_ALONE);
  }
  const { library, picks, hidden } = rest;
  const { operations, all } = useMemo(() => {
    const copies = new Map(picks.map((one) => [one.stack, one.copies]));
    return { operations: open ? changeOperations(library, [...copies.keys()], chosenFields(choice), (stack) => copies.get(stack)!) : [], all: copiesPicked(picks) };
  }, [open, library, picks, choice]);
  const count = operations.reduce((sum, one) => sum + (one.op === "edit" ? one.copies ?? one.entry.expected_quantity ?? 0 : 0), 0);
  const isChosen = Object.keys(chosenFields(choice)).length > 0;
  const tooMany = operations.length > MOST_AT_ONCE; // in parts it would not be all or nothing
  const coded = codeChanges(library, operations);
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (count > 0 && !tooMany) onChange(operations, `Changed ${counted(count, "copy")} to ${wordsOf(library, choice)}`);
  };
  return (
    <Dialog
      open={open}
      onClose={onClose}
      title="Change selected"
      actions={<><Button onClick={onClose}>Cancel</Button><Button look="main" type="submit" form={form} disabled={count === 0 || tooMany}>Change {counted(isChosen ? count : all, "copy")}</Button></>}
    >
      <form id={form} className="cards-picked-change" onSubmit={submit}>
        <HiddenNote hidden={hidden} of={all} />
        <ChangeFields vocabulary={library.vocabulary} value={choice} onChange={(changes) => setChoice((now) => ({ ...now, ...changes }))} />
        <p className="small" role="status">
          {tooMany ? `At most ${MOST_AT_ONCE.toLocaleString("en-US")} lines change in one step. These are ${operations.length.toLocaleString("en-US")}.`
            : isChosen && count < all && (count === 0 ? "They are like this already." : `${counted(all - count, "copy")} ${all - count === 1 ? "is" : "are"} like this already.`)}
          {coded && !tooMany && <span>The set code changes with the language{coded.copies < count && ` for ${counted(coded.copies, "copy")}`}: {coded.from} becomes {coded.to}.</span>}
        </p>
      </form>
    </Dialog>
  );
}

const wordsOf = ({ vocabulary }: Library, { language, condition, edition }: FieldChoice): string => [
  vocabulary.languages.find(({ id }) => id === language)?.label,
  vocabulary.conditions.find(({ id }) => id === condition)?.label,
  edition !== KEEP && (edition === "1st" ? "1st edition" : "Unlimited"),
].filter(Boolean).join(", ");

/** Asked only if some of the copies are not in sight. */
export function RemoveWindow({ open, picks, hidden, onClose, onRemove }: Omit<WindowProps, "library"> & { onRemove: (shownOnly: boolean) => void }) {
  const now = { all: copiesPicked(picks), hidden };
  const [last, setLast] = useState(now); // stays while the window closes
  if (open && (now.all !== last.all || now.hidden !== last.hidden)) setLast(now);
  const { all, hidden: outside } = last;
  return (
    <Dialog
      open={open}
      onClose={onClose}
      title={`Remove ${counted(all, "copy")}?`}
      actions={
        <>
          <Button onClick={onClose}>Cancel</Button>
          {outside < all && <Button onClick={() => onRemove(true)}>Only the {(all - outside).toLocaleString("en-US")} shown</Button>}
          <Button look="danger" onClick={() => onRemove(false)}>Remove {counted(all, "copy")}</Button>
        </>
      }
    >
      <HiddenNote hidden={outside} of={all} />
    </Dialog>
  );
}

const FEW = 60;

interface PickedProps {
  open: boolean;
  library: Library;
  picked: Picked;
  byKey: ReadonlyMap<string, number>;
  /** The stacks that the page shows. */
  shown: ReadonlySet<number>;
  copies: number;
  gone: number;
  onPick: (change: (before: Picked) => Picked) => void;
  onClose: () => void;
  onClear: () => void;
}

/** Everything that is selected, also what another search has left. Here a part of equal copies can be chosen too. */
export function PickedWindow({ open, copies, onClose, onClear, ...rest }: PickedProps) {
  return (
    <Dialog open={open} onClose={onClose} title={`${counted(copies, "copy")} selected`} actions={<><Button onClick={onClear}>Clear</Button><Button look="main" onClick={onClose}>Done</Button></>}>
      <PickedLists {...rest} />
    </Dialog>
  );
}

function PickedLists({ library, picked, byKey, shown, gone, onPick }: Omit<PickedProps, "open" | "copies" | "onClose" | "onClear">) {
  // A line that is unticked stays, so that nothing jumps and it can be ticked again.
  const [keys] = useState(() => [...picked.keys()]);
  const [most, setMost] = useState(FEW);
  const overview = useQuery(overviewQuery).data;
  const { cards, printings, stacks, rarities } = library;
  const cardOf = (stack: number) => printings.card[stacks.printing[stack]!]!;
  const all = keys.flatMap((key) => byKey.get(key) ?? []).toSorted((a, b) => Number(shown.has(a)) - Number(shown.has(b)) || cards.nameRank[cardOf(a)]! - cards.nameRank[cardOf(b)]! || a - b);
  const line = (stack: number) => {
    const key = keyOf(library.collection!, stack);
    const card = cardOf(stack);
    const printing = stacks.printing[stack]!;
    const name = cards.name[card]!;
    const has = picked.get(key);
    const quantity = stacks.quantity[stack]!;
    const traits = traitsOf(library, stack);
    return (
      <Row
        key={key}
        title={name}
        select={{ name: `${name}, ${stacks.code[stack]!}`, checked: has !== undefined, onChange: (on) => onPick((before) => ticked(library, before, [stack], on)) }}
        before={<Thumb picture={rowPicture(library, overview, card, printing, [stack], { asCard: false, ownScans: false }).address} />}
        detail={<span className="cards-picked-cells"><span>{stacks.code[stack]} <RarityStamp rarity={rarities[printings.rarity[printing]!]!} /></span><CopyMarks traits={traits} always /><StoragePlace traits={traits} /></span>}
        actions={quantity > 1 && (
          <span className="cards-picked-number">
            <Stepper label={`How many of ${quantity} copies of ${name}`} value={Math.min(has ?? 0, quantity)} min={1} max={quantity} disabled={has === undefined} onChange={(next) => onPick((before) => new Map(before).set(key, next))} />
            <small>of {quantity.toLocaleString("en-US")}</small>
          </span>
        )}
      />
    );
  };
  const some = all.slice(0, most);
  const parts = [{ title: "Not in this search", of: some.filter((stack) => !shown.has(stack)) }, { title: "In this search", of: some.filter((stack) => shown.has(stack)) }].filter(({ of }) => of.length > 0);
  return (
    <div className="cards-picked">
      {gone > 0 && <Note>{gone === 1 ? "1 more copy was" : `${gone.toLocaleString("en-US")} more copies were`} changed, moved or removed meanwhile, and {gone === 1 ? "is" : "are"} not selected any more.</Note>}
      {parts.map(({ title, of }) => (
        <section key={title} aria-label={title}>
          {(parts.length > 1 || !shown.has(of[0]!)) && <h3>{title}</h3>}
          <List label={title}>{of.map(line)}</List>
        </section>
      ))}
      {all.length > most && <Button look="quiet" onClick={() => setMost(most + 200)}>{(all.length - most).toLocaleString("en-US")} more lines</Button>}
    </div>
  );
}
