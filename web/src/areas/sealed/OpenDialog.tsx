import { useState } from "react";
import { useNavigate } from "react-router";

import { api, take } from "../../api/client";
import type { components } from "../../api/schema";
import { useOpenLibrary } from "../../data/openLibrary";
import { besides, centsOf, type Opening, openingAddress, step, useLedgerChange } from "../../data/openings";
import { Button } from "../../ui/Button";
import { Combobox } from "../../ui/Combobox";
import { Dialog } from "../../ui/Dialog";
import { Select, TextField } from "../../ui/Field";
import { Icon } from "../../ui/Icon";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { fieldsReady, useField } from "../../ui/useField";
import { numberOf, wholeNumber } from "./ProductDialog";
import { ProductPicture } from "../../ui/ProductPicture";
import { closedLots, euro, euroOf, freeName, lotText, type Product, TYPES } from "./words";

const FORM = "sealed-open";
type Start = components["schemas"]["StartOpening"];
interface Wanted { body: Start; product: string; name: string; scan: boolean }

/** Opens one copy. What it holds is asked only as long as nobody has said it. */
export function OpenDialog({ open, product, openings, onClose }: { open: boolean; product: Product | undefined; openings: readonly Opening[]; onClose: () => void }) {
  const go = useNavigate();
  const [scan, setScan] = useState(true);
  const start = useLedgerChange(
    async ({ body, product: title, name, scan: into }: Wanted, key) => {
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
  return (
    <Dialog
      open={open} onClose={onClose} title={`Open ${product?.product.name ?? "it"}?`}
      actions={
        <>
          <Button type="submit" form={FORM} busy={start.busy && !scan} onClick={() => setScan(false)}>Open, scan later</Button>
          <Button look="main" type="submit" form={FORM} busy={start.busy && scan} onClick={() => setScan(true)}><Icon name="camera" />Open and scan</Button>
        </>
      }
    >
      <NotSavedNote change={start} />
      {product && <Contents product={product} openings={openings} onSave={(body, name) => start.run({ body, name, product: product.product.name, scan })} />}
    </Dialog>
  );
}

function Contents({ product: { product, stock, price, missing }, openings, onSave }: { product: Product; openings: readonly Opening[]; onSave: (body: Start, name: string) => void }) {
  const { library } = useOpenLibrary();
  const lots = closedLots(stock.lots);
  const [lot, setLot] = useState(lots[0]?.id ?? "");
  const chosen = lots.find(({ id }) => id === lot);
  const [set, setSet] = useState<string | null>(null);
  const [asksSet, setAsksSet] = useState(false);
  const lacks = (value: string) => missing.includes(value);
  const packs = useField(product.packs_per_box ? `${product.packs_per_box}` : "", wholeNumber(0, false));
  const cards = useField(product.cards_per_pack ? `${product.cards_per_pack}` : "", wholeNumber(1, numberOf(packs.value) === 0));
  const fixed = useField("", wholeNumber(0, false));
  const name = useField(freeName(product.name, openings), (text) => (text.trim() ? undefined : "Enter a name"));
  const asksPacks = lacks("packs_per_box") || (product.packs_per_box ?? 0) > 1;
  const asksCards = lacks("cards_per_pack") || typeof product.cards_per_pack === "number";
  const code = library?.sets.find(({ id }) => id === set)?.code;
  const cost = chosen && centsOf(chosen.cost);
  const fields = [...(asksPacks ? [packs] : []), ...(asksCards ? [cards] : []), ...(lacks("fixed_count") ? [fixed] : []), name];
  const submit = (form: HTMLFormElement) => {
    setAsksSet(lacks("set_codes") && !code);
    if (!fieldsReady(form, fields) || (lacks("set_codes") && !code)) return;
    onSave({
      product_id: product.id, ...(chosen && { lot_id: chosen.id }), remember: true, allow_unknown: false, method: "value",
      ...(asksPacks && { packs: numberOf(packs.value) }), ...(asksCards && { cards_per_pack: numberOf(cards.value) }),
      ...(lacks("fixed_count") && { fixed_count: numberOf(fixed.value) }), ...(code && { set_codes: [code] }),
    }, name.value.trim());
  };
  return (
    <form id={FORM} className="sealed-form" noValidate onSubmit={(event) => { event.preventDefault(); submit(event.currentTarget); }}>
      <div className="sealed-about">
        <ProductPicture codes={product.set_codes ?? []} name={product.name} />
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
      {asksSet && !code && <p className="sealed-wrong" role="alert">Choose the set its cards are from</p>}
      <div className="sealed-pair">
        {asksPacks && <TextField label="Packs" inputMode="numeric" {...packs.props} />}
        {asksCards && <TextField label="Cards per pack" inputMode="numeric" {...cards.props} />}
      </div>
      {lacks("fixed_count") && <TextField label={asksPacks ? "Cards besides the packs" : "Cards in it"} hint={asksPacks ? "Promos that lie in every one. 0 if there are none" : undefined} inputMode="numeric" {...fixed.props} />}
      <TextField label="Name" autoComplete="off" maxLength={200} {...name.props} />
      <p className="small">Scanned cards go to it by themselves until all are recorded.</p>
    </form>
  );
}
