import "./WhereFrom.css";

import { queryOptions, useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { api, take } from "../api/client";
import { messageOf } from "../api/errors";
import { type From, isRunning, type Opening, openingsQuery, useSayFrom } from "../data/openings";
import type { Item } from "../data/scan";
import { Button, ButtonLink } from "./Button";
import { CheckBox, Select } from "./Field";
import { Icon } from "./Icon";
import { LoadingRows } from "./Loading";
import { Note } from "./Note";
import { NotSavedNote } from "./NotSavedNote";
import { List, Row } from "./Row";
import { Stepper } from "./Stepper";
import { useKeys } from "./useKeys";

type Card = Pick<Item, "id" | "revision" | "name" | "product" | "state">;
const choicesQuery = ({ id, revision }: Card) => queryOptions({
  queryKey: ["scan", "products", id, revision],
  queryFn: ({ signal }) => take(api.GET("/api/v1/scan/items/{item_id}/products", { params: { path: { item_id: id } }, signal })),
});

interface Choice extends Omit<From, "items" | "keep"> {
  key: string;
  detail: string;
}
const packName = (name: string, pack: number | null) => (pack === null ? name : pack === 0 ? `${name}, fixed contents` : `${name}, pack ${pack}`);
const closedText = (packs: number | null | undefined) => (typeof packs === "number" ? `${packs.toLocaleString("en-US")} ${packs === 1 ? "pack" : "packs"} closed` : "");

function choicesOf(cards: readonly Card[], running: readonly Opening[], found: Awaited<ReturnType<NonNullable<ReturnType<typeof choicesQuery>["queryFn"]>>> | undefined): Choice[] {
  const now = cards.length === 1 ? cards[0]!.product : null;
  const saved = cards.every(({ state }) => state === "saved");
  const own = now && running.find(({ id }) => id === now.opening_id);
  const before = now && now.pack > 1 ? now.pack - 1 : undefined;
  const full = own?.packs.started.find(({ pack }) => pack === before);
  const others = found ? found.products.map(({ opening_id: opening, name, pack, packs_unopened: closed, cautions }) => ({ opening, name, pack, detail: [closedText(closed), ...cautions].filter(Boolean).join(", ") }))
    : running.map(({ id, name, packs }) => ({ opening: id, name, pack: packs.current, detail: closedText(packs.unopened) }));
  return [
    ...(now && own && before !== undefined ? [{
      key: "before", opening: own.id, pack: before, name: packName(own.name, before),
      detail: full?.size ? `${full.recorded >= full.size ? "Full, would have" : "Would have"} ${full.recorded + 1} cards` : "The pack before",
    }] : []),
    ...others.filter(({ opening, pack }) => !(now?.opening_id === opening && now.pack === pack)).map(({ opening, name, pack, detail }) => ({ key: opening, opening, name: packName(name, pack), detail })),
    ...(found?.orders ?? []).map(({ lot_id: order, name, date }) => ({ key: order, opening: null, order, name: "the ordered copy", detail: `${name}, ordered ${date}` })),
    { key: "none", opening: null, name: "not from a product", detail: saved ? "Stays in your collection" : "A single, a trade or a gift" },
  ];
}
const titleOf = ({ order, opening, name }: Choice) => (order ? "The ordered copy" : opening === null ? "Not from a product" : name);

/**
 * From which opened product scanned cards are: one press says it. `asked`: the server could not tell, so the answer can
 * also count for the next cards.
 */
export function WhereFrom({ cards, asked = false, inWindow = false, onDone }: { cards: readonly Card[]; asked?: boolean; /** Its keys are those of the window. */ inWindow?: boolean; onDone: (ids: string[], step?: string | null) => void }) {
  const only = cards.length === 1 ? cards[0]! : undefined;
  const openings = useQuery(openingsQuery);
  const found = useQuery({ ...choicesQuery(only ?? { id: "", revision: 0, name: null, product: null, state: "ready" }), enabled: only !== undefined });
  const [keep, setKeep] = useState(true);
  const [other, setOther] = useState(false);
  const say = useSayFrom(onDone, inWindow);
  const running = openings.data?.filter(isRunning) ?? [];
  const isReady = openings.data !== undefined && (!only || found.data !== undefined);
  const choices = isReady ? choicesOf(cards, running, found.data) : [];
  const several = asked && choices.filter(({ opening }) => opening !== null).length > 1;
  const choose = ({ opening, pack, order, name }: Choice) => say.run({ items: cards, opening, pack, order, name, keep: several && keep });
  useKeys(asked ? Object.fromEntries(choices.slice(0, 9).map((choice, index) => [`${index + 1}`, () => choose(choice)])) : {}, inWindow);
  const error = openings.error ?? found.error;
  if (!isReady) {
    return error ? <Note kind="bad" action={<Button small onClick={() => void Promise.all([openings.refetch(), only && found.refetch()])}>Try again</Button>}>{messageOf(error)}</Note>
      : <LoadingRows count={3} label="Loading the opened products" />;
  }
  return (
    <div className="where-from">
      <NotSavedNote change={say} />
      <List label="Where from">
        {only?.product && <Row before={<Icon name="check" />} title={packName(only.product.name, only.product.pack)} detail="Now" />}
        {choices.map((choice, index) => (
          <Row
            key={choice.key} before={<Icon name={choice.opening === null ? (choice.order ? "money" : "cards") : "sealed"} />} title={titleOf(choice)} detail={choice.detail} onOpen={() => choose(choice)}
            {...(asked && index < 9 && { figure: <kbd>{index + 1}</kbd> })}
          />
        ))}
      </List>
      {several && <CheckBox label="The same for the next cards" checked={keep} onChange={({ target }) => setKeep(target.checked)} />}
      {running.length === 0 ? <div><ButtonLink small to="/sealed">Sealed products</ButtonLink></div>
        : other ? <Another running={running} start={only?.product ?? null} busy={say.busy} onChoose={(choice) => choose(choice)} />
          : <div><Button look="quiet" small onClick={() => setOther(true)}>Another product or pack</Button></div>}
    </div>
  );
}

function Another({ running, start, busy, onChoose }: { running: readonly Opening[]; start: Card["product"]; busy: boolean; onChoose: (choice: Choice) => void }) {
  const [opening, setOpening] = useState(running.find(({ id }) => id === start?.opening_id)?.id ?? running[0]!.id);
  const chosen = running.find(({ id }) => id === opening) ?? running[0]!;
  const [typed, setTyped] = useState<number>();
  const pack = typed ?? (start?.opening_id === chosen.id ? start.pack : (chosen.packs.current ?? 1));
  return (
    <form onSubmit={(event) => { event.preventDefault(); onChoose({ key: "other", opening: chosen.id, pack, name: packName(chosen.name, pack), detail: "" }); }}>
      <Select label="Product" value={chosen.id} onChange={({ target }) => { setOpening(target.value); setTyped(undefined); }}>
        {running.map(({ id, name }) => <option key={id} value={id}>{name}</option>)}
      </Select>
      <div>
        <span>Pack{chosen.fixed && <small> 0 is what lies in every box</small>}</span>
        <Stepper label="Pack" min={chosen.fixed ? 0 : 1} max={chosen.packs.total ?? 1000} value={pack} onChange={setTyped} />
      </div>
      <div><Button type="submit" busy={busy}>Move there</Button></div>
    </form>
  );
}
