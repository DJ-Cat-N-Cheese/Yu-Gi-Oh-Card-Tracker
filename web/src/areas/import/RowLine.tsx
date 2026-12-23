import { useEffect, useRef, useState } from "react";

import { cardPicture } from "../../data/addresses";
import { rateText } from "../../data/currency";
import type { CopyTraits, Library } from "../../data/library";
import { rarityOf } from "../../data/scan";
import { Button } from "../../ui/Button";
import { Chip } from "../../ui/Chip";
import { CopyMarks, StoragePlace } from "../../ui/CopyMarks";
import { Icon } from "../../ui/Icon";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Changeable, wasOrdered } from "../../ui/OrderChange";
import { RarityStamp } from "../../ui/Rarity";
import { Row, Thumb } from "../../ui/Row";
import { Stepper } from "../../ui/Stepper";
import { type Draft, type ImportRow, type RowChange, useDraftChange } from "./data";
import { amount, askWords, changeWords, checkWords, foundWords, goneOf, isLeftOut, isOpen, isOrder, rowRate, rowWords, spotWords } from "./words";

const FEW = 4;

function traitsOf(row: ImportRow, library: Library | undefined): CopyTraits | undefined {
  if (!row.language || !row.condition) return undefined;
  return {
    language: library?.vocabulary.languages.find(({ id }) => id === row.language) ?? { id: row.language, label: row.language },
    condition: library?.vocabulary.conditions.find(({ id }) => id === row.condition) ?? { id: row.condition, label: row.condition, short: row.condition },
    firstEdition: row.first_edition, storage: row.target_storage,
  };
}

/** The number somebody chose, shown at once and sent one after the other; the last one counts. */
function useCopies(row: ImportRow, change: ReturnType<typeof useDraftChange>, failed: boolean) {
  const [wanted, setWanted] = useState<number>();
  const sent = useRef<number>(undefined);
  const { run, busy } = change;
  useEffect(() => {
    if (wanted === undefined || busy || failed || wanted === sent.current) return;
    sent.current = wanted;
    run({ row: row.id, change: { quantity: wanted } });
  }, [busy, failed, row.id, run, wanted]);
  const [seen, setSeen] = useState(row);
  if (seen !== row) {
    setSeen(row);
    if (!busy) setWanted(undefined); // the server's number is the newer one
  }
  return {
    copies: failed ? row.quantity : (wanted ?? row.quantity),
    choose: (value: number) => {
      sent.current = undefined;
      setWanted(value);
    },
  };
}

/** One row of the file, what becomes of it, and the few things that are changed most often. */
export function RowLine({ row, draft, library, heading, onOpen, onRefund }: { row: ImportRow; draft: Draft; library: Library | undefined; heading: string | undefined; onOpen: () => void; onRefund: () => void }) {
  const change = useDraftChange(draft.id);
  const { copies, choose } = useCopies(row, change, change.problem !== undefined);
  const order = isOrder(draft);
  const ready = draft.state === "ready" && row.saved_by === null;
  const [out, open] = [isLeftOut(row), isOpen(row)];
  const send = (what: RowChange) => change.run({ row: row.id, change: what });
  const { printing, not_received: { refunded } } = row;
  const traits = row.kind === "card" ? traitsOf(row, library) : undefined;
  const rarity = rarityOf(library, printing?.rarity ?? null);
  const pictures = new Set((printing ? [printing] : row.alternatives).map((one) => cardPicture(one.image_id ?? one.card_id)));
  const picture = pictures.size === 1 ? [...pictures][0] : undefined; // several stand beside the choices
  const name = printing?.name || row.name || row.source_text;
  const text = order && row.quantity > 1 ? `${name} ×${row.quantity}` : name;
  const price = row.unit_amount === null ? null : amount(order ? (row.line_amount ?? row.unit_amount) : row.unit_amount, row.currency);
  const gone = goneOf(row);
  const found = order ? foundWords(row, draft.options) : "";
  const lacking = row.arrived - row.found;
  const spots = [...row.choose, ...row.others];
  const asksPlace = found !== "" && draft.options.record_purchase && draft.options.overwrite_prices && (row.place !== null || spots.length > 0);
  const all = order && gone > 0 && row.arrived === 0;
  const why = order ? changeWords(row) : "";
  const plain = row.kind === "sealed" ? "Sealed" : row.kind === "accessory" ? "Accessory" : row.kind === "storage" ? "Storage" : undefined;
  return (
    <>
      {heading && <li className="import-set"><h3>{heading}</h3></li>}
      <Row
        title={all ? wasOrdered(text) : text}
        before={<span className={all ? "order-gone" : undefined}><Thumb picture={picture} icon={row.kind === "sealed" ? "sealed" : row.kind === "storage" ? "storage" : row.kind === "unread" ? "file" : "cards"} /></span>}
        {...(row.kind !== "storage" && ready && { onOpen })}
        select={ready && !order ? { name, checked: !out, onChange: (take) => send({ exclude: !take }) } : undefined}
        state={out ? "marked" : undefined}
        detail={(
          <span className="import-detail">
            {traits && <CopyMarks traits={traits} />}
            {printing && <span>{printing.set_code}</span>}
            {rarity && printing && <RarityStamp rarity={rarity} />}
            {plain && <span>{plain}</span>}
            {traits && row.target_storage && <StoragePlace traits={traits} />}
            {open ? <span className="import-asks" data-tip={row.reason}><Icon name="warning" />{askWords(row)}</span> : !all && <span>{found || rowWords(row)}</span>}
            {why && <span className="order-why">{why}</span>}
            {open && row.version_hint && <span>Cardmarket says {row.version_hint}</span>}
            {ready && !out && row.unit_rate && <span>{rowRate(row.unit_rate, row.currency, rateText(row.unit_rate.eur))}</span>}
            {!open && row.notes.length > 0 && <span className="import-asks" data-tip={row.notes.join("\n")}><Icon name="info" />{checkWords(row)}</span>}
          </span>
        )}
        figure={all && price !== null ? wasOrdered(price) : price}
        actions={ready && (order && !out && !open ? (
          <>
            {(gone > 0 || (found && lacking > 0) || asksPlace) && (
              <span className="import-actions">
                {asksPlace && spots.slice(0, FEW).map((spot) => <PlaceButton key={`${spot.storage ?? ""}\n${spot.position ?? ""}`} draft={draft} row={row} spot={spot} name={name} />)}
                {asksPlace && row.place !== null && <Button small look="quiet" busy={change.busy} aria-label={`${name}: another place`} onClick={() => send({ place: null })}>Another place</Button>}
                {gone > 0 && <Button small aria-label={refunded === null ? `Create refund for ${name}` : `${amount(refunded, row.currency)} back for ${name}, change`} onClick={onRefund}>{refunded === null ? "Create refund" : `${amount(refunded, row.currency)} back`}</Button>}
                {found && lacking > 0 && (row.added_copies === 0
                  ? <Button small busy={change.busy} aria-label={`Add ${lacking === 1 ? "it" : "them"}: ${name}`} onClick={() => send({ there: row.found })}>Add {lacking === 1 ? "it" : `the ${lacking}`}</Button>
                  : <Button small look="quiet" busy={change.busy} aria-label={`Do not add ${name}`} onClick={() => send({ there: draft.options.mode === "prices_only" ? null : row.arrived })}>Do not add</Button>)}
              </span>
            )}
            <Changeable />
          </>
        ) : (
          <span className="import-actions">
            {open && row.kind === "card" && !printing && <Choices row={row} busy={change.busy} onChoose={(id, for_equal) => send({ printing: { card_id: id.card_id, variant_id: id.variant_id }, for_equal })} onOpen={onOpen} />}
            {open && row.kind === "sealed" && <Products row={row} busy={change.busy} onChoose={send} onOpen={onOpen} />}
            {open && (row.kind === "unread" || (printing && !row.target_storage && row.storage)) && <Button small onClick={onOpen}>Correct</Button>}
            {!order && !out && (row.kind === "card" || row.kind === "sealed") && <Stepper label={`Copies of ${name}`} min={1} max={100_000} value={copies} onChange={choose} />}
          </span>
        ))}
      />
      {change.problem && <li className="import-row-note"><NotSavedNote change={change} /></li>}
    </>
  );
}

/** One of the places a card can be in. Each has a change of its own, so another one pressed while the first is being saved counts too. */
function PlaceButton({ draft, row, spot, name }: { draft: Draft; row: ImportRow; spot: ImportRow["choose"][number]; name: string }) {
  const change = useDraftChange(draft.id);
  const isAsked = row.choose.length > 0;
  return (
    <>
      <Button
        small {...(!isAsked && { look: "quiet" as const })} busy={change.busy} aria-label={`${name}: those in ${spotWords(spot)}`}
        onClick={() => change.run({ row: row.id, change: { place_too: { storage: spot.storage, position: spot.position } } })}
      >{isAsked ? capital(spotWords(spot)) : `Rather ${spotWords(spot)}`}, {spot.copies}</Button>
      <NotSavedNote change={change} />
    </>
  );
}

const capital = (text: string) => text.slice(0, 1).toUpperCase() + text.slice(1);

/** What it can be, one press each. Nothing is chosen before. */
function Choices({ row, busy, onChoose, onOpen }: { row: ImportRow; busy: boolean; onChoose: (printing: ImportRow["alternatives"][number], forEqual: boolean) => void; onOpen: () => void }) {
  const [forEqual, setForEqual] = useState(false);
  const { alternatives: all } = row;
  if (all.length === 0) return <Button small onClick={onOpen}>Find the card</Button>;
  const why = !row.reason.endsWith("printings fit; choose one.") && <span className="small import-why">{row.reason}</span>;
  if (all.length > FEW || row.alternatives_total > FEW) return <>{why}<Button small onClick={onOpen}>Choose the printing</Button></>;
  const equal = row.equal_rows;
  const names = new Set(all.map(({ card_id }) => card_id)).size > 1;
  const codes = new Set(all.map(({ set_code }) => set_code)).size > 1;
  const sets = new Set(all.map(({ set_name }) => set_name)).size > 1;
  const isValued = all.some(({ value }) => value !== null);
  const images = [...new Set(all.map(({ image_id }) => image_id))];
  return (
    <>
      {why}
      {all.map((one) => (
        <Button key={`${one.card_id}/${one.variant_id}`} small disabled={busy} onClick={() => onChoose(one, forEqual)}>
          {images.length > 1 && <Thumb picture={cardPicture(one.image_id ?? one.card_id)} />}
          {[names && one.name, (codes || !one.in_catalog) && one.set_code, sets && one.set_name, one.rarity || "No rarity", !names && images.length > 1 && `artwork ${images.indexOf(one.image_id) + 1}`, one.value !== null ? amount(one.value, "EUR") : isValued && "value unknown"].filter(Boolean).join(", ")}
        </Button>
      ))}
      <Button small look="quiet" onClick={onOpen}>Another</Button>
      {equal > 0 && <Chip on={forEqual} onChange={setForEqual}>Also for {equal === 1 ? "the equal line" : `${equal} equal lines`}</Chip>}
    </>
  );
}

function Products({ row, busy, onChoose, onOpen }: { row: ImportRow; busy: boolean; onChoose: (change: RowChange) => void; onOpen: () => void }) {
  const { product_alternatives: known, proposed_product: fresh } = row;
  return (
    <>
      {known.slice(0, FEW - 1).map((product) => <Button key={product.id} small disabled={busy} onClick={() => onChoose({ product_id: product.id })}>{product.name}</Button>)}
      {fresh && <Button small disabled={busy} onClick={() => onChoose({ new_product: fresh })}>New product</Button>}
      {known.length >= FEW && <Button small look="quiet" onClick={onOpen}>Another</Button>}
    </>
  );
}
