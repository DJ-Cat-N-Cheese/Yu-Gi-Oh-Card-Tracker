import { useQuery } from "@tanstack/react-query";
import { type Ref, useEffect, useImperativeHandle, useState } from "react";

import { ConnectionError } from "../../api/errors";
import { signOf } from "../../data/currency";
import type { Library } from "../../data/library";
import { collectionName } from "../../data/openCollection";
import { positionWords } from "../../data/positions";
import type { CardPrinting } from "../../data/printings";
import { productsQuery } from "../../data/products";
import { Button } from "../../ui/Button";
import { AmountField, CheckBox, RadioList, Select, TextField } from "../../ui/Field";
import { Loading } from "../../ui/Loading";
import { Note } from "../../ui/Note";
import { PrintingPicker } from "../../ui/PrintingPicker";
import { Segmented } from "../../ui/Segmented";
import { useField } from "../../ui/useField";
import { useAmount } from "../../ui/useReadField";
import { reasonOf, saleOptionsQuery, type SaleQuestion, type Schemas } from "./data";
import { Decision } from "./Decision";
import { type Copy, type EntryType, type FormLine, type Stack, sourcesFor, takeFrom } from "./formLines";
import { amount, copies, dayWords, lineWords, lookOf, signed, textOf } from "./words";

type Item = Schemas["ItemRef"];
type Kind = "card" | "sealed" | "accessory";
const KINDS: { value: Kind; label: string }[] = [{ value: "card", label: "Card" }, { value: "sealed", label: "Sealed" }, { value: "accessory", label: "Other" }];

/** What the form needs from the line that is open: its fields for the check, and then the line itself. */
export interface EditorHandle {
  fields: Pick<ReturnType<typeof useField>, "problem" | "show">[];
  /** Undefined: something else than a field is missing, and the editor says it. */
  line: () => FormLine | undefined;
}

export interface EditorProps {
  line: FormLine;
  type: EntryType;
  library: Library | undefined;
  /** Of the whole entry, for what a sale would earn. */
  about: Pick<SaleQuestion, "currency" | "fx_rate" | "costs" | "without"> & { date: string | null };
  /** Where the cards of a new sale lie. null: nothing is taken out. */
  collection: string | null;
  /** The answer of the server is awaited: what changes meanwhile is most likely this very sale. */
  isSaving: boolean;
  /** Its answer was lost: the sale may be saved. */
  isUnknown: boolean;
  /** The amount as it is typed. */
  onCents: (cents: number | null) => void;
  ref: Ref<EditorHandle>;
}

const ASK_AGAIN_MS = 3000;

const itemOf = (printing: CardPrinting, facets: Record<string, string>): Item => ({
  kind: "card", key: `${printing.card_id}/${printing.variant_id}`, game: "yugioh", label: `${printing.name} ${printing.set_code}`, facets,
  info: { set_code: printing.set_code, rarity: printing.rarity, image_id: printing.image_id ?? null },
});
const printingOf = ({ item, image }: FormLine): CardPrinting | null => {
  if (item?.kind !== "card") return null;
  const [card, variant] = item.key.split("/");
  const { name, code, rarity } = lineWords({ item, label: "" });
  return { card_id: Number(card), variant_id: variant ?? null, name, set_code: code, rarity, image_id: image };
};

export function LineEditor({ line, type, library, about, collection, isSaving, isUnknown, onCents, ref }: EditorProps) {
  const isSale = type === "sell";
  const isNew = line.id === null;
  const [kind, setKind] = useState<Kind>(line.item?.kind === "sealed" || line.item?.kind === "accessory" ? line.item.kind : line.item || (isNew && type !== "expense") ? "card" : "accessory");
  const [start] = useState(() => printingOf(line));
  const [printing, setPrinting] = useState(start);
  const [product, setProduct] = useState(line.item?.kind === "sealed" ? line.item.key : "");
  const facets = line.item?.facets ?? {};
  const [language, setLanguage] = useState(facets["language"] ?? "");
  const [condition, setCondition] = useState(facets["condition"] ?? "");
  const [edition, setEdition] = useState(facets["edition"] ?? "");
  const [problem, setProblem] = useState<string | null>(); // null: what stands in the way of the purchases, as long as it does
  const products = useQuery({ ...productsQuery, enabled: kind === "sealed" });
  const isExpense = type === "expense";
  const isText = isExpense || kind === "accessory";

  const name = useField(isText ? lineWords(line).name.replace("Not named", "") : "", (text) => (text.trim() ? undefined : "Enter what it was"));
  const count = useField(`${line.quantity}`, (text) => (/^[1-9]\d{0,5}$/.test(text.trim()) ? undefined : "Enter how many"));
  const paid = useAmount({ currency: signOf(about.currency), strict: true, optional: !isSale, start: line.cents ?? undefined });
  const quantity = Number(count.value) || 0;
  useEffect(() => onCents(paid.value), [onCents, paid.value]);

  const chosen = products.data?.find(({ product: one }) => one.id === product)?.product;
  const cardFacets = isSale ? facets : { ...(language && { language }), ...(condition && { condition }), ...(edition && { edition }) };
  const item: Item | null = isText ? (isExpense ? line.item : { kind: "accessory", key: name.value.trim(), game: "yugioh", label: name.value.trim() })
    : kind === "sealed" ? (chosen ? { kind: "sealed", key: chosen.id, game: "yugioh", label: chosen.name } : line.item?.key === product ? line.item : null)
      : printing?.variant_id ? (printing === start && isSale ? line.item : itemOf(printing, cardFacets)) : null;

  const sale = useSale({ line, item: isSale && !isText ? item : null, quantity, cents: paid.value, about, collection: isNew && kind === "card" ? collection : null, isSaving, isUnknown });

  useImperativeHandle(ref, () => ({
    fields: [...(isText ? [name] : []), ...(line.reason === "refund" ? [] : [count]), paid],
    line: () => {
      const chosenNothing = isText || item ? undefined : kind === "card" ? "Choose the card and its printing." : "Choose the product.";
      const missing = chosenNothing ?? sale.problem;
      setProblem(chosenNothing ?? (sale.problem === undefined ? undefined : null));
      if (missing || !sale.isAnswered()) return undefined;
      const same = item !== null && item.key === line.item?.key && item.kind === line.item.kind;
      return {
        ...line, item, label: isText ? name.value.trim() : same && line.label ? line.label : (item?.label ?? ""), image: kind === "card" && !isText ? (printing?.image_id ?? null) : null,
        quantity: line.reason === "refund" ? line.quantity : quantity, cents: paid.value, ...(isSale && sale.result),
      };
    },
  }));

  const words = isSale ? "Received" : type === "adjust" ? "Money back" : "Paid";
  return (
    <div className="money-form money-editor">
      {!isExpense && type !== "adjust" && isNew && <Segmented label="Kind of item" value={kind} options={KINDS} onChange={(next) => { setKind(next); setProblem(undefined); }} />}
      {type === "adjust" ? <p>{lineWords(line).name}</p> : isText ? <TextField label={isExpense ? "What for" : "Name"} placeholder={isExpense ? "Sleeves, postage, membership" : "Sleeves"} autoComplete="off" {...name.props} />
        : kind === "sealed" ? (
          products.data?.length === 0 ? <Note>There are no sealed products yet. Create one under Sealed products, then it can be chosen here.</Note> : (
            <Select label="Product" value={product} onChange={({ target }) => { setProduct(target.value); setProblem(undefined); }}>
              <option value="" disabled>{products.data ? "Choose the product" : "Loading the products"}</option>
              {line.item?.kind === "sealed" && !chosen && <option value={line.item.key}>{line.item.label}</option>}
              {products.data?.map(({ product: one }) => <option key={one.id} value={one.id}>{one.name}</option>)}
            </Select>
          )
        ) : library ? <PrintingPicker library={library} start={start} onChoose={(one) => { setPrinting(one); setProblem(undefined); }} /> : (
          // As high as the field that comes, so that the window does not move under a finger.
          <div className="field"><span aria-hidden="true">Card</span><div className="input money-waits"><Loading lines={1} label="Loading the cards" /></div></div>
        )}
      <div className="money-pair">
        {line.reason !== "refund" && <TextField label="Copies" inputMode="numeric" autoComplete="off" {...count.props} />}
        <AmountField label={quantity > 1 ? `${words} for all ${copies(quantity)}` : words} hint={type === "adjust" || isSale ? undefined : "Empty: not known"} {...paid.props} />
      </div>
      {type === "buy" && kind === "card" && (
        <div className="money-three">
          <Select label="Language" value={language} onChange={({ target }) => setLanguage(target.value)}>
            <option value="">Not said</option>
            {library?.vocabulary.languages.map((one) => <option key={one.id} value={one.id}>{one.label}</option>)}
          </Select>
          <Select label="Condition" value={condition} onChange={({ target }) => setCondition(target.value)}>
            <option value="">Not said</option>
            {library?.vocabulary.conditions.map((one) => <option key={one.id} value={one.id}>{one.label}</option>)}
          </Select>
          <Select label="Edition" value={edition} onChange={({ target }) => setEdition(target.value)}>
            <option value="">Not said</option>
            <option value="1st">1st edition</option>
            <option value="unlimited">Unlimited</option>
          </Select>
        </div>
      )}
      {isSale && !isText && item && sale.part}
      <div role="alert">{(problem === null ? !sale.failed && sale.problem : problem) && <Note kind="bad">{problem ?? sale.problem}</Note>}</div>
    </div>
  );
}

const placeWords = ({ storage, position, condition, language, first_edition: first }: Stack): string =>
  [language, condition, first && "1st edition", storage ? `${storage}${position ? ` ${positionWords(position)}` : ""}` : "no storage"].filter(Boolean).join(", ");
const ORIGIN = { buy: "bought", open: "opened", adjust: "taken over" } as const;

/** Which copy was sold, what that earns, and out of which stack it leaves the collection. */
function useSale({ line, item, quantity, cents, about, collection, isSaving, isUnknown }: { line: FormLine; item: Item | null; quantity: number; cents: number | null; about: EditorProps["about"]; collection: string | null; isSaving: boolean; isUnknown: boolean }) {
  const first = line.sources?.length === 1 ? line.sources[0]!.lot : undefined;
  const [copy, setCopy] = useState<Copy>(first ? { kind: "lot", lot: first } : line.unknown === line.quantity ? { kind: "unknown" } : { kind: "oldest" });
  const [take, setTake] = useState(line.asked === undefined || line.takes.length > 0);
  const [place, setPlace] = useState(line.takes[0] && placeWords(line.takes[0]));
  const enabled = item !== null && about.date !== null && quantity > 0;
  const question: SaleQuestion = {
    item: `${item?.kind}:${item?.key}`, date: about.date ?? "", quantity: quantity || 1, amount: textOf(cents), costs: about.costs, currency: about.currency, fx_rate: about.fx_rate,
    language: item?.facets?.["language"] ?? null, without: about.without, collection,
  };
  // From Save until its result is known, what was chosen from stays as it was: what is gone since is most likely this
  // very sale, and only the same request again is not done twice. Who changes the form gets the present state.
  const asks = JSON.stringify(question);
  const [sent, setSent] = useState<{ asks: string; data: Schemas["SaleOptionsOut"] | undefined }>();
  // Without an answer it asks again by itself, as the server may only be starting anew. A refusal stays as it is.
  const { data: loaded, error, isFetching, refetch } = useQuery({ ...saleOptionsQuery(question), enabled: enabled && sent?.asks !== asks, refetchInterval: ({ state }) => (state.error instanceof ConnectionError ? ASK_AGAIN_MS : false) });
  // Snapshot only the editor present when saving starts. A line opened while waiting still needs its own answer.
  const [wasSaving, setWasSaving] = useState(isSaving);
  if (wasSaving !== isSaving) setWasSaving(isSaving);
  if (isSaving && !wasSaving && !sent) setSent({ asks, data: loaded });
  else if (!isSaving && !isUnknown && sent) setSent(undefined);
  const data = sent?.asks === asks ? sent.data : loaded; // also if an answer still comes that was asked for before Save
  const asked = JSON.stringify([item?.kind, item?.key, item?.facets?.["language"], about.date, quantity, collection]);
  const untouched = line.id !== null && item === line.item && quantity === line.quantity;
  const kept = { sources: line.sources, unknown: line.unknown, takes: line.takes };
  const { choices, stacks } = data ?? { choices: [], stacks: [] };
  const available = choices.reduce((sum, one) => sum + one.available, 0);
  const whole = choices.filter((one) => one.available >= quantity);
  const now: Copy = copy.kind === "lot" && !whole.some(({ lot_id: lot }) => lot === copy.lot) ? { kind: "oldest" } : copy.kind === "oldest" && whole.length > 0 && whole[0] === choices[0] ? { kind: "lot", lot: whole[0]!.lot_id } : copy;
  const at = Math.max(0, stacks.findIndex((stack) => placeWords(stack) === place));
  const taken = collection && take && stacks.length > 0 ? takeFrom(stacks, at, quantity) : [];
  const several = line.sources && line.sources.length > 1 && untouched && copy.kind === "oldest";
  const from = several ? { sources: line.sources, unknown: line.unknown } : sourcesFor(now, quantity, available);

  // What somebody has seen here is saved, or it is asked for again. Another device can sell the same copy meanwhile.
  const isKnown = enabled && data !== undefined && !isFetching;
  const wasAsked = line.asked === asked;
  const [purchase, seePurchase] = useSeen(`${asked} ${JSON.stringify(copy)}`, JSON.stringify([from.sources, from.unknown]), isKnown, wasAsked ? JSON.stringify([line.sources, line.unknown]) : undefined);
  const [cards, seeCards] = useSeen(`${asked} ${take} ${place}`, taken && JSON.stringify(taken), isKnown, wasAsked ? JSON.stringify(line.takes) : undefined);
  const [tries, setTries] = useState(0);
  const isOther = purchase || cards;
  const isAnswered = () => {
    if (isOther) setTries(tries + 1);
    return !isOther;
  };
  if (!enabled || !data) {
    return { isAnswered, result: untouched ? kept : { sources: undefined, unknown: undefined, takes: [] }, problem: enabled && !untouched ? (error ? `The purchases could not be loaded. ${reasonOf(error)}` : "The purchases are still loading.") : undefined, failed: enabled && !!error, part: !enabled ? null : error
      ? <Note kind="bad" action={<Button small onClick={() => void refetch()}>Try again</Button>}>The purchases could not be loaded. {reasonOf(error)}</Note>
      : <Loading lines={1} label="Loading the purchases" /> };
  }
  const result = { ...from, takes: taken ?? [], asked };
  const problem = collection && take && stacks.length > 0 && !taken ? `${collectionName(collection)} has only ${copies(stacks.reduce((sum, one) => sum + one.quantity, 0))}. Change the number, or do not take them out.` : undefined;
  const spread = !whole.includes(choices[0]!) && available > 0;
  const part = (
    <>
      {choices.length === 0 ? (
        <p className="small">{data.on_the_way > 0 ? `${copies(data.on_the_way)} are still on the way. ` : ""}No purchase is recorded for it, so this counts as received money, not as profit.</p>
      ) : (
        <div className="money-choice"><RadioList
          label="Which copy?" value={now.kind === "lot" ? now.lot : now.kind}
          onChange={(value) => setCopy(value === "oldest" || value === "unknown" ? { kind: value } : { kind: "lot", lot: value })}
          options={[
            ...(spread ? [{ value: "oldest", label: <><b>The oldest first</b><small>{available < quantity ? `${copies(quantity - available)} without a known cost` : `from ${choices.length} purchases`}</small></> }] : []),
            ...whole.map((one) => ({ value: one.lot_id, label: <><b>{amount(one.cost)}</b>, {ORIGIN[one.origin]} {dayWords(one.date)}{one.bought_from && ` from ${one.bought_from}`}<small>{one.result === null ? "result not known" : <>result after fees and postage: <span className={lookOf(one.result)}>{signed(one.result)}</span></>}</small></> })),
            { value: "unknown", label: <>Cost unknown<small>counts as received money, not as profit</small></> },
          ]}
        /></div>
      )}
      {collection && (stacks.length === 0 ? <p className="small">None of it is in {collectionName(collection)}, so nothing is taken out.</p> : (
        <>
          <CheckBox label={`Take ${quantity > 1 ? "the copies" : "the card"} out of ${collectionName(collection)}`} checked={take} onChange={({ target }) => setTake(target.checked)} />
          {take && stacks.length > 1 && (
            <Select label="From" value={at} onChange={({ target }) => setPlace(placeWords(stacks[Number(target.value)]!))}>
              {stacks.map((stack, index) => <option key={placeWords(stack)} value={index}>{copies(stack.quantity)}, {placeWords(stack)}</option>)}
            </Select>
          )}
        </>
      ))}
      {isOther && !isSaving && (
        <Decision reason={tries || undefined} action={<Button small onClick={() => { seePurchase(); seeCards(); }}>Go on with this</Button>}>
          <b>{quantity > 1 ? "These copies were" : "This copy was"} sold or changed meanwhile.</b> {[
            cards && stacks.length > 0 && "Another copy would be taken out now.", // that there is none stands above
            purchase && choices.length > 0 && "It would count for another purchase now.",
          "If this sale is recorded there already, press Cancel.",
          ].filter(Boolean).join(" ")}
        </Decision>
      )}
    </>
  );
  return { isAnswered, result, problem, failed: false, part };
}

/**
 * Whether `now` is something else than what was shown for the same `question`, and what accepts it. Undefined: nothing that
 * could be saved. `before`: what was shown when this line was open the last time.
 */
function useSeen(question: string, now: string | undefined, isKnown: boolean, before: string | undefined): [isOther: boolean, accept: () => void] {
  const [seen, setSeen] = useState({ question: before === undefined ? undefined : question, now: before });
  if (isKnown && (seen.question !== question || (seen.now === undefined && now !== undefined))) setSeen({ question, now });
  return [seen.question === question && seen.now !== undefined && now !== undefined && seen.now !== now, () => setSeen({ question, now })];
}
