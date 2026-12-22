import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { api, take } from "../../api/client";
import { useOpenLibrary } from "../../data/openLibrary";
import { imageOf, isRunning, type OpeningDetail, openingsQuery, onceKnown, type Pull, useAsOpened, useLedgerChange } from "../../data/openings";
import type { CardPrinting } from "../../data/printings";
import { asksLanguage } from "../../data/setCodes";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { AmountField, Select } from "../../ui/Field";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { PrintingPicker } from "../../ui/PrintingPicker";
import { Stepper } from "../../ui/Stepper";
import { fieldsReady, useField } from "../../ui/useField";
import { useAmount } from "../../ui/useReadField";
import { useFresh } from "./data";
import { useMovePulls } from "./useOpening";
import { cardOf, codeOf, countOf, languageOf, packName, pullName, rarityNameOf } from "./words";

export function MovePulls({ open, pulls: now, from, onClose, onMoved }: { open: boolean; pulls: Pull[] | undefined; from: OpeningDetail; onClose: () => void; onMoved: () => void }) {
  const pulls = useAsOpened(open, now) ?? [];
  const move = useMovePulls(onMoved);
  const data = useAsOpened(open, useQuery(openingsQuery).data) ?? [];
  const targets = data.filter((one) => isRunning(one) || one.id === from.id);
  const [id, setId] = useState(from.id);
  const target = targets.find((one) => one.id === id) ?? targets[0];
  const [typed, setTyped] = useState<number>();
  const pack = typed ?? target?.packs.current ?? 1;
  useFresh(open, () => { setId(from.id); setTyped(undefined); });
  const what = pulls.length === 1 ? pullName(pulls[0]!) : countOf(pulls.length, "card");
  return (
    <Dialog
      open={open} onClose={onClose} title={`Move ${what}`}
      actions={<><Button onClick={onClose}>Cancel</Button><Button look="main" busy={move.busy} onClick={() => target && move.run({ cards: pulls.map(({ id: pull }) => pull), opening: target.id, pack, say: `${what}: ${target.name}, ${packName(pack).toLowerCase()}` })}>Move</Button></>}
    >
      <NotSavedNote change={move} />
      <div className="sealed-form">
        <Select label="Product" value={target?.id ?? ""} onChange={({ target: { value } }) => { setId(value); setTyped(undefined); }}>
          {targets.map((one) => <option key={one.id} value={one.id}>{one.name}</option>)}
        </Select>
        <div className="sealed-line"><span>Pack{target?.fixed && <small> 0 is what lies in every copy</small>}</span><Stepper label="Pack" min={target?.fixed ? 0 : 1} max={target?.packs.total ?? 1000} value={pack} onChange={setTyped} /></div>
      </div>
    </Dialog>
  );
}

const FORM = "sealed-pull";
interface Wanted { pull: Pull; card: CardPrinting | null; language: string | null; cents: number | null; market: boolean }

/** Only what was changed here. Condition, language and edition stay as the copy has them now, unless the language was asked for. */
function bodyOf({ card, language, cents, market }: Wanted) {
  return {
    ...(card && { card: { card_id: card.card_id, variant_id: card.variant_id!, name: card.name, set_code: card.set_code, rarity: card.rarity, image_id: card.image_id ?? null, ...(language && { language }) } }),
    ...(cents !== null && { value: (cents / 100).toFixed(2) }), market_value: market,
  };
}

export function ChangePull({ open, pull: now, onClose }: { open: boolean; pull: Pull | undefined; onClose: () => void }) {
  const pull = useAsOpened(open, now);
  const change = useLedgerChange(
    (wanted: Wanted, key) => take(api.PATCH("/api/v1/openings/cards/{pull_id}", { params: { path: { pull_id: wanted.pull.id } }, body: bodyOf(wanted), headers: key })),
    ({ pull: one, card }) => `Changed ${card?.name || pullName(one)}`, onClose,
  );
  const save = (wanted: Wanted) => (wanted.card || wanted.cents !== null || wanted.market ? onceKnown(change)(wanted) : onClose());
  return (
    <Dialog open={open} onClose={onClose} title={pull ? `Change ${pullName(pull)}` : "Change"} actions={<><Button onClick={onClose}>Cancel</Button><Button look="main" type="submit" form={FORM} busy={change.busy}>Save</Button></>}>
      <NotSavedNote change={change} />
      {pull && <ChangeForm pull={pull} onSave={save} />}
    </Dialog>
  );
}

function ChangeForm({ pull, onSave }: { pull: Pull; onSave: (wanted: Wanted) => void }) {
  const { library } = useOpenLibrary();
  const id = cardOf(pull);
  const variant = pull.item.key.split("/").slice(1).join("/");
  const start: CardPrinting | null = id === null ? null : { card_id: id, variant_id: variant, name: pullName(pull), set_code: codeOf(pull), rarity: rarityNameOf(pull), image_id: imageOf(pull) };
  const [card, setCard] = useState<CardPrinting | null>(start);
  const [value, setValue] = useState<"keep" | "own" | "market">("keep");
  const own = useAmount({});
  const isSame = card?.card_id === id && card?.variant_id === variant;
  const language = useField("", (text) => (text ? undefined : "Choose the language of your copy"));
  const spoken = languageOf(pull);
  const asks = !isSame && card !== null && library !== undefined && asksLanguage(card.set_code, { code: codeOf(pull), language: spoken }, library.vocabulary.regions);
  const fields = [...(asks ? [language] : []), ...(value === "own" ? [own] : [])];
  return (
    <form id={FORM} className="sealed-form" noValidate onSubmit={(event) => { event.preventDefault(); if (fieldsReady(event.currentTarget, fields)) onSave({ pull, card: isSame ? null : card, language: asks ? language.value : null, cents: value === "own" ? own.value : null, market: value === "market" }); }}>
      <PrintingPicker library={library} start={start} language={spoken} onChoose={(one) => { setCard(one); language.set(""); }} />
      {asks && (
        <Select label="Language" hint={`${card.set_code} is the code of an English card`} value={language.value} error={language.props.error} onChange={({ target }) => language.set(target.value)}>
          <option value="" disabled>Choose the language of your copy</option>
          {library.vocabulary.languages.map((one) => <option key={one.id} value={one.id}>{one.label}</option>)}
        </Select>
      )}
      <Select label="Value on the opening day" value={value} onChange={({ target }) => setValue(target.value as typeof value)}>
        <option value="keep">As it is</option>
        <option value="own">Enter one</option>
        <option value="market">Look up the market price again</option>
      </Select>
      {value === "own" && <AmountField label="Value" {...own.props} />}
    </form>
  );
}
