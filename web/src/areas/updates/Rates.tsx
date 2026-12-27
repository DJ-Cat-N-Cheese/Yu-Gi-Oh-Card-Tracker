import { type QueryClient, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useId, useState } from "react";

import { api, take } from "../../api/client";
import { messageOf } from "../../api/errors";
import { type Once, useChange } from "../../data/change";
import { checkRate, CURRENCIES } from "../../data/currency";
import { dayNumber, shortDate, today } from "../../data/money";
import { type Rate, type Rates as Listed, rateQuery, ratesQuery } from "../../data/rates";
import { refresh } from "../../data/refresh";
import { newKey } from "../../data/tries";
import { sayDone, sayWithUndo } from "../../data/undo";
import { Button, ButtonLink } from "../../ui/Button";
import { RateField } from "../../ui/CurrencyField";
import { Dialog } from "../../ui/Dialog";
import { DateField, Select, TextField } from "../../ui/Field";
import { Icon } from "../../ui/Icon";
import { Loading } from "../../ui/Loading";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { List, Row } from "../../ui/Row";
import { say } from "../../ui/say";
import { fieldsReady, useField } from "../../ui/useField";
import { useDay } from "../../ui/useReadField";
import { useCloseAfterSave, useTellBusy } from "../../ui/useTellBusy";
import { rateRows, seemsWrong } from "./rateRows";

type Place = { currency: string; day: string };
const SHOWS = ["purchases", "sealed", "collections"] as const;
const NAMES = new Intl.DisplayNames("en", { type: "currency" });
const OTHER = "other";
const OLD_DAYS = 5; // the ECB never pauses longer

/** With the year: a rate can be from long ago. */
const dayWords = (day: string): string => `${shortDate(day)} ${day.slice(0, 4)}`;
const nameOf = (currency: string): string => {
  const name = NAMES.of(currency);
  return name === undefined || name === currency ? "" : name;
};
const entriesWords = (count: number): string => (count === 1 ? "1 purchase or sale" : `${count.toLocaleString("en-US")} purchases and sales`);

/** What one euro is worth: by itself from the European Central Bank, or entered by hand. */
export function Rates() {
  const { data, error, refetch } = useQuery(ratesQuery);
  const [open, setOpen] = useState<Partial<Place>>();
  const [all, setAll] = useState(false);
  const change = useSetRate();
  if (!data) return error ? <Note kind="bad" action={<Button small onClick={() => void refetch()}>Try again</Button>}>The exchange rates could not be loaded.</Note> : <Loading />;
  const { first, more } = rateRows(data);
  return (
    <div className="updates-rates">
      <State rates={data} />
      <NotSavedNote change={change} />
      <section aria-labelledby="rates-today">
        <h3 id="rates-today">For 1 €</h3>
        <List label="Exchange rates today">{[...first, ...(all ? more : [])].map((rate) => <RateRow key={rate.currency} rate={rate} onOpen={() => setOpen({ currency: rate.currency })} />)}</List>
        <div className="updates-by-hand-line">
          <Button small onClick={() => setOpen({})}><Icon name="plus" />Enter a rate</Button>
          {more.length > 0 && <Button small look="quiet" aria-expanded={all} onClick={() => setAll(!all)}>{all ? "Fewer currencies" : `${more.length} more currencies`}</Button>}
        </div>
      </section>
      {data.by_hand.length > 0 && (
        <section aria-labelledby="rates-by-hand">
          <h3 id="rates-by-hand">By hand</h3>
          <List label="Rates entered by hand">
            {data.by_hand.map(({ currency, day, per_eur, ecb }) => (
              <Row
                key={`${currency} ${day}`} title={`${currency}, ${dayWords(day)}`} detail={ecb ? `ECB: ${ecb}` : "Not from the ECB"} figure={per_eur}
                onOpen={() => setOpen({ currency, day })}
                actions={<Button small look="quiet" disabled={change.busy} aria-label={`${ecb ? "Use the ECB rate again" : "Remove"}: ${currency}, ${dayWords(day)}`} onClick={() => change.run({ currency, day, value: null })}>{ecb ? "Use the ECB rate again" : "Remove"}</Button>}
              />
            ))}
          </List>
        </section>
      )}
      <RateDialog place={open} known={data.today} onClose={() => setOpen(undefined)} />
    </div>
  );
}

/** Where the rates are from, and what somebody should know about them. */
function State({ rates }: { rates: Listed }) {
  const { newest_day: newest, on, problem, hand_problem: damaged, without_rate: missing } = rates;
  const isOld = newest !== null && dayNumber(today()) - dayNumber(newest) > OLD_DAYS;
  return (
    <>
      {damaged && <Note kind="bad">The rates entered by hand cannot be read, so no rate is filled in. <small>{damaged}</small></Note>}
      {isOld ? <Note kind="warn">{on ? "No newer rates came" : "Updates are off"}. The last ones are from {dayWords(newest)}{on && problem ? `: ${problem}` : ""}.</Note>
        : <p className="small">{newest ? `European Central Bank, ${dayWords(newest)}` : on ? "The rates of the European Central Bank come with the next update." : "Updates are off, so there are no rates of the European Central Bank."}</p>}
      {missing > 0 && <Note kind="warn" action={<ButtonLink small to="/money/purchases?show=unknown">Show them</ButtonLink>}>{entriesWords(missing)} without an exchange rate</Note>}
    </>
  );
}

function RateRow({ rate, onOpen }: { rate: Rate; onOpen: () => void }) {
  const name = nameOf(rate.currency);
  return <Row title={rate.currency} detail={rate.source === "hand" ? `${name ? `${name}, by` : "By"} hand, ${dayWords(rate.day)}` : name} figure={rate.per_eur} onOpen={onOpen} />;
}

/** Saved orders keep their rate until somebody wants the new one for them. One undo for all of them. */
function giveToOrders(client: QueryClient, { currency, day }: Place, once: Once = { "Idempotency-Key": newKey() }): void {
  void take(api.POST("/api/v1/exchange-rates/{currency}/{day}/entries", { params: { path: { currency, day } }, headers: once }))
    .then(
      ({ entries, operation_id: id }) => sayDone(client, `New rate for ${entriesWords(entries)}`, { undo_id: id }),
      (error: unknown) => say(`Not changed. ${messageOf(error)}`, { bad: true, action: { label: "Try again", run: () => giveToOrders(client, { currency, day }, once) } }),
    )
    .finally(() => void refresh(client, SHOWS));
}

/** Enters a rate, or with `null` takes it away. Saved purchases and sales are only offered, never changed. */
function useSetRate(onSaved?: () => void) {
  const client = useQueryClient();
  return useChange({
    send: ({ currency, day, value }: Place & { value: string | null }, once) => {
      const params = { path: { currency, day } };
      return value === null ? take(api.DELETE("/api/v1/exchange-rates/{currency}/{day}", { params, headers: once }))
        : take(api.PUT("/api/v1/exchange-rates/{currency}/{day}", { params, body: { per_eur: value }, headers: once }));
    },
    refreshes: SHOWS,
    onSaved: (done, { currency, day, value }) => {
      if (done && done.was !== done.now) {
        const { was, now, entries } = done;
        sayWithUndo(client, value === null ? `${currency} by hand removed` : `1 € = ${value} ${currency} on ${dayWords(day)}`, SHOWS,
          (once) => take(api.POST("/api/v1/exchange-rates/{currency}/{day}/undo", { params: { path: { currency, day } }, body: { was, now }, headers: once })),
          entries > 0 ? { label: `Use for ${entries.toLocaleString("en-US")} saved ${entries === 1 ? "order" : "orders"}`, run: () => giveToOrders(client, { currency, day }) } : undefined);
      }
      onSaved?.();
    },
  });
}

function RateDialog({ place, known, onClose }: { place: Partial<Place> | undefined; known: readonly Rate[]; onClose: () => void }) {
  const form = useId();
  const [busy, setBusy] = useState(false);
  return (
    <Dialog open={place !== undefined} onClose={onClose} title="Exchange rate" actions={<><Button onClick={onClose}>Cancel</Button><Button look="main" type="submit" form={form} busy={busy}>Save</Button></>}>
      <RateForm id={form} start={place ?? {}} known={known} onBusy={setBusy} onDone={onClose} />
    </Dialog>
  );
}

function RateForm({ id, start, known, onBusy, onDone }: { id: string; start: Partial<Place>; known: readonly Rate[]; onBusy: (busy: boolean) => void; onDone: () => void }) {
  const choices = [...new Set([...CURRENCIES, ...known.map(({ currency }) => currency), ...(start.currency ? [start.currency] : [])])].filter((one) => one !== "EUR");
  const [chosen, setChosen] = useState(start.currency ?? "USD");
  const other = useField("", (text) => (/^[a-z]{3}$/i.test(text.trim()) && text.trim().toUpperCase() !== "EUR" ? undefined : "Enter its three letters, for example TWD"));
  const day = useDay({ past: true, start: start.day ?? today() });
  const currency = chosen === OTHER ? (other.problem ? "" : other.value.trim().toUpperCase()) : chosen;
  const { data } = useQuery(rateQuery(currency, day.value ?? ""));
  const found = data?.currency === currency && data.date === day.value ? data : undefined;
  // Until somebody types, the field shows the rate that counts.
  const [typed, setTyped] = useState<string>();
  const rate = useField("", () => checkRate(typed ?? found?.rate?.per_eur ?? ""));
  const value = typed ?? found?.rate?.per_eur ?? "";
  const close = useCloseAfterSave(onDone);
  const change = useSetRate(close);
  const { busy } = change;
  useTellBusy(busy, onBusy);
  const run = (next: string | null) => {
    change.run({ currency, day: day.value!, value: next });
  };
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (fieldsReady(event.currentTarget, [...(chosen === OTHER ? [other] : []), day, rate])) run(value.trim().replace(",", "."));
  };
  const listed = found?.ecb ?? undefined;
  const hint = found?.rate ? `${found.rate.source === "ecb" ? "European Central Bank" : "By hand"}, ${dayWords(found.rate.day)}: ${found.rate.per_eur}` : found ? "Not known for this day" : undefined;
  return (
    <form id={id} className="updates-rate" noValidate onSubmit={submit}>
      <Select label="Currency" value={chosen} onChange={({ target }) => { setChosen(target.value); setTyped(undefined); }}>
        {choices.map((one) => <option key={one} value={one}>{[one, nameOf(one)].filter(Boolean).join(", ")}</option>)}
        <option value={OTHER}>Another currency</option>
      </Select>
      {chosen === OTHER && <TextField label="Its three letters" autoCapitalize="characters" autoComplete="off" maxLength={3} {...other.props} />}
      <DateField label="Day" {...day.props} />
      <RateField currency={currency || "Units"} amount={null} hint={hint} {...rate.props} value={value} onChange={(event) => { rate.props.onChange(event); setTyped(event.target.value); }} />
      {listed !== undefined && !checkRate(value) && seemsWrong(value, listed) && <Note kind="warn">Far from the {listed} of the European Central Bank. Is it the rate for 1 €?</Note>}
      {found?.by_hand && <Button small look="quiet" busy={change.busy} onClick={() => run(null)}>{found.ecb ? `Use the ECB rate again: ${found.ecb}` : "Remove this rate"}</Button>}
      <NotSavedNote change={change} />
    </form>
  );
}
