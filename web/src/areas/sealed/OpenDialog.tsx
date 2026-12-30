import { useState } from "react";
import { useNavigate } from "react-router";

import { api, take } from "../../api/client";
import type { components } from "../../api/schema";
import { useOpenLibrary } from "../../data/openLibrary";
import { besides, centsOf, type Opening, openingAddress, step, useLedgerChange } from "../../data/openings";
import { Button } from "../../ui/Button";
import { Combobox } from "../../ui/Combobox";
import { Dialog } from "../../ui/Dialog";
import { CheckBox, Select, TextField } from "../../ui/Field";
import { Icon } from "../../ui/Icon";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { fieldsReady, useField } from "../../ui/useField";
import { ownPictureOf } from "./data";
import { numberOf, wholeNumber } from "./ProductDialog";
import { ProductPicture } from "../../ui/ProductPicture";
import { closedLots, euro, euroOf, freeName, lotText, type Product, TYPES } from "./words";

const FORM = "sealed-open";
type Start = components["schemas"]["StartOpening"];
interface Wanted { body: Start; of: Product; name: string; scan: boolean }

/** Opens one copy. What it holds is asked only as long as nobody has said it. */
export function OpenDialog({ open, product: chosen, openings, onClose }: { open: boolean; product: Product | undefined; openings: readonly Opening[]; onClose: () => void }) {
  const go = useNavigate();
  const [scan, setScan] = useState(true);
  const [sent, setSent] = useState<Wanted>();
  const start = useLedgerChange(
    async ({ body, of: { product: { name: title } }, name, scan: into }: Wanted, key) => {
      const saved = await take(api.POST("/api/v1/openings", { body, headers: step(key, "open") }));
      const path = { opening_id: saved.opening.id };
      const missing = [
        ...(name === title ? [] : await besides(take(api.PATCH("/api/v1/openings/{opening_id}", { params: { path }, body: { name, contents_from_product: false }, headers: step(key, "name") })), "It is open, but its name was not saved.")),
        ...(into ? await besides(take(api.PUT("/api/v1/openings/scan-target", { body: path, headers: step(key, "scan") })), "It is open, but cards are not scanned into it yet.") : []),
      ];
      return { ...saved, warnings: [...saved.warnings, ...missing] };
    },
    ({ name }) => `Opened ${name}`,
    (saved, { scan: into }) => {
      onClose();
      if (into) void go("/scan");
      else if (saved) void go(openingAddress(saved.opening.id));
    },
  );
  // Until it is known whether it was opened, the window shows what was sent, also after it was closed: nothing else can be opened.
  const isLocked = start.problem?.saved === "unknown";
  const before = isLocked || start.busy ? sent : undefined;
  const product = before?.of ?? chosen;
  const save = (body: Start, name: string) => {
    if (isLocked) return start.again();
    const wanted = { body, name, of: product!, scan };
    setSent(wanted);
    start.run(wanted);
  };
  return (
    <Dialog
      open={open} onClose={onClose} title={`Open ${product?.product.name ?? "it"}?`}
      actions={
        <>
          <Button type="submit" form={FORM} busy={start.busy && !scan} disabled={isLocked && scan} onClick={() => setScan(false)}>Open, scan later</Button>
          <Button look="main" type="submit" form={FORM} busy={start.busy && scan} disabled={isLocked && !scan} onClick={() => setScan(true)}><Icon name="camera" />Open and scan</Button>
        </>
      }
    >
      <NotSavedNote change={start} />
      {product && <Contents product={product} openings={openings} sent={before} isLocked={isLocked} onSave={save} />}
    </Dialog>
  );
}

const start = (now: number | null | undefined, before: number | null | undefined): string => `${before ?? (now || "")}`;
const said = (value: string): boolean => value.trim() !== "";
/** Filled in as what is known, or as it was `sent`. */
function Contents({ product: { product, stock, price, missing }, openings, sent, isLocked, onSave }: { product: Product; openings: readonly Opening[]; sent: Wanted | undefined; isLocked: boolean; onSave: (body: Start, name: string) => void }) {
  const { library } = useOpenLibrary();
  const lots = closedLots(stock.lots);
  const [lot, setLot] = useState(sent?.body.lot_id ?? lots[0]?.id ?? "");
  const chosen = lots.find(({ id }) => id === lot);
  const [set, setSet] = useState<string | null>(() => library?.sets.find(({ code: one }) => one === sent?.body.set_codes?.[0])?.id ?? null);
  const [asksSet, setAsksSet] = useState(false);
  const lacks = (value: string) => missing.includes(value);
  const [isUnsure, setUnsure] = useState(sent?.body.allow_unknown ?? false); // nobody knows what is in it; it can be said later
  const fixed = useField(start(null, sent?.body.fixed_count), wholeNumber(0, isUnsure));
  // No pack is right only where cards lie in every copy, as in a deck.
  const hasFixed = !!product.fixed_cards?.length || (lacks("fixed_count") ? (numberOf(fixed.value) ?? 0) > 0 : (product.fixed_count ?? 0) > 0);
  const packs = useField(start(product.packs_per_box, sent?.body.packs), wholeNumber(hasFixed ? 0 : 1, isUnsure));
  const cards = useField(start(product.cards_per_pack, sent?.body.cards_per_pack), wholeNumber(1, isUnsure || numberOf(packs.value) === 0));
  const name = useField(sent?.name ?? freeName(product.name, openings), (text) => (text.trim() ? undefined : "Enter a name"));
  const asksPacks = lacks("packs_per_box") || (product.packs_per_box ?? 0) > 1;
  const asksCards = lacks("cards_per_pack") || typeof product.cards_per_pack === "number";
  const code = library?.sets.find(({ id }) => id === set)?.code;
  const cost = chosen && centsOf(chosen.cost);
  const fields = [...(asksPacks ? [packs] : []), ...(asksCards ? [cards] : []), ...(lacks("fixed_count") ? [fixed] : []), name];
  const submit = (form: HTMLFormElement) => {
    if (isLocked) return onSave({} as Start, ""); // only repeats what was sent
    const lacksSet = lacks("set_codes") && !code && !isUnsure;
    setAsksSet(lacksSet);
    if (!fieldsReady(form, fields) || lacksSet) return;
    onSave({
      product_id: product.id, ...(chosen && { lot_id: chosen.id }), remember: true, allow_unknown: isUnsure, method: "value",
      ...(asksPacks && said(packs.value) && { packs: numberOf(packs.value) }), ...(asksCards && said(cards.value) && { cards_per_pack: numberOf(cards.value) }),
      ...(lacks("fixed_count") && said(fixed.value) && { fixed_count: numberOf(fixed.value) }), ...(code && { set_codes: [code] }),
    }, name.value.trim());
  };
  return (
    <form id={FORM} className="sealed-form" noValidate onSubmit={(event) => { event.preventDefault(); submit(event.currentTarget); }}>
      <fieldset className="sealed-lock" disabled={isLocked}>
      <div className="sealed-about">
        <ProductPicture own={ownPictureOf(product)} codes={product.set_codes ?? []} name={product.name} />
        <p>
          {TYPES[product.type]}{cost === null || cost === undefined ? ", price unknown" : `, bought for ${euro(Math.round(cost / chosen!.quantity))}`}.
          {price?.amount && <> Sealed, it is worth <b>{euroOf(price.amount)}</b> today.</>}
        </p>
      </div>
      {lots.length > 1 && (
        <Select label="Which copy" value={lot} onChange={({ target }) => setLot(target.value)}>
          {lots.map((one) => <option key={one.id} value={one.id}>{lotText(one)}</option>)}
        </Select>
      )}
      {lacks("set_codes") && <Combobox label="Set" placeholder="Name or code" value={set} onChange={setSet} options={library?.sets.map(({ id, code: short, name: label }) => ({ value: id, label, detail: short })) ?? []} />}
      {asksSet && !code && !isUnsure && <p className="sealed-wrong" role="alert">Choose the set its cards are from</p>}
      <div className="sealed-pair">
        {asksPacks && <TextField label="Packs" inputMode="numeric" {...packs.props} />}
        {asksCards && <TextField label="Cards per pack" inputMode="numeric" {...cards.props} />}
      </div>
      {lacks("fixed_count") && <TextField label={asksPacks ? "Cards besides the packs" : "Cards in it"} hint={asksPacks ? "Promos that lie in every one. 0 if there are none" : undefined} inputMode="numeric" {...fixed.props} />}
      {missing.length > 0 && <CheckBox label="I do not know all of this" checked={isUnsure} onChange={({ target }) => setUnsure(target.checked)} />}
      {missing.length > 0 && isUnsure && <p className="small">Leave empty what you do not know. You can say it later with Change; until then there may be no verdict.</p>}
      <TextField label="Name" autoComplete="off" maxLength={200} {...name.props} />
      <p className="small">Scanned cards go to it by themselves until all are recorded.</p>
      </fieldset>
    </form>
  );
}
