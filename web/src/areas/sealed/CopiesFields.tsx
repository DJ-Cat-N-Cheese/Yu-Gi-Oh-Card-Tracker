import { useState } from "react";

import { checkRate, rateOf, signOf } from "../../data/currency";
import type { Library } from "../../data/library";
import { today } from "../../data/money";
import { CurrencySelect, RateField } from "../../ui/CurrencyField";
import { AmountField, DateField, Select, TextField } from "../../ui/Field";
import { Stepper } from "../../ui/Stepper";
import { useField } from "../../ui/useField";
import { useAmount, useDay } from "../../ui/useReadField";
import type { Copies } from "./data";

/** How many, when, for how much, in which language, and from whom. An empty price means that nobody knows it. */
export function useCopies(withSeller: boolean) {
  const [quantity, setQuantity] = useState(1);
  const [currency, setCurrency] = useState("EUR");
  const [language, setLanguage] = useState("");
  const [seller, setSeller] = useState("");
  const date = useDay({ past: true, start: today() });
  const total = useAmount({ currency: signOf(currency), optional: true });
  const rate = useField("", (text) => (currency === "EUR" || total.value === null ? undefined : checkRate(text)));
  return {
    fields: [date, total, rate],
    get value(): Copies {
      const paid = total.value !== null;
      return {
        quantity, date: date.value ?? today(), total: total.value === null ? null : (total.value / 100).toFixed(2), currency: paid ? currency : "EUR", note: "",
        ...(paid && currency !== "EUR" && { fx_rate: rateOf(rate.value) }), language: language || null, counterparty: withSeller ? seller.trim() : "",
      };
    },
    view: (library: Library | undefined) => (
      <>
        <div className="sealed-line"><span>Copies</span><Stepper label="Copies" min={1} max={10_000} value={quantity} onChange={setQuantity} /></div>
        <div className="sealed-pair">
          <DateField label="Bought on" {...date.props} />
          <Select label="Language" value={language} onChange={({ target }) => setLanguage(target.value)}>
            <option value="">Not said</option>
            {library?.vocabulary.languages.map(({ id, label }) => <option key={id} value={id}>{label}</option>)}
          </Select>
        </div>
        <div className="sealed-pair">
          <AmountField label={quantity > 1 ? "Paid for all together" : "Paid"} hint="Empty if you do not know" {...total.props} />
          <CurrencySelect value={currency} onChange={setCurrency} />
        </div>
        {currency !== "EUR" && <RateField currency={currency} {...rate.props} />}
        {withSeller && <TextField label="Seller" autoComplete="off" value={seller} onChange={({ target }) => setSeller(target.value)} />}
      </>
    ),
  };
}
