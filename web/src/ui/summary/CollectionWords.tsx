import { cardLine, useCardText } from "../../data/cardText";
import { editionOf, openPrinting, stacksOfPrinting } from "../../data/copies";
import { copiesOf as copiesOfPrinting, groupOf, type Library, printingPrice, printingWithId, traitsOf } from "../../data/library";
import { longDate, type PriceValue, pricesWords, ValueSum } from "../../data/money";
import { positionWords } from "../../data/positions";
import { Bone } from "../Loading";
import { Price, PriceTotal } from "../Price";
import { readCard } from "./card";

const MOST = 5;

const hasAmount = (price: PriceValue | undefined): price is PriceValue => price !== undefined && price.amount !== null;

interface CollectionWordsProps {
  library: Library;
  /** The `data-card` of the element. */
  name: string;
  prices: boolean;
  copiesOf: ((printing: number) => readonly number[]) | undefined;
}

/** First what a collector asks: which printing, how many, where and worth what. Then what the card does. */
export function CollectionWords({ library, name, prices, copiesOf }: CollectionWordsProps) {
  const { id, printing: wanted } = readCard(name);
  const card = library.cardOf.get(id);
  const { text, isLoading } = useCardText(library, card);
  if (card === undefined) return null;
  const all = [...groupOf(library.printingsOfCard, card)];
  const owned = all.filter((printing) => copiesOfPrinting(library, printing) > 0);
  // A card stands for all its printings. With only one of them there is just this one to tell about.
  const only = wanted === undefined ? (owned.length === 1 ? owned[0] : all.length === 1 ? all[0] : undefined) : printingWithId(library, card, wanted);
  return (
    <>
      <b>{library.cards.name[card]}</b>
      {only === undefined
        ? <Printings library={library} card={card} all={all} owned={owned} prices={prices} />
        : <Printing library={library} printing={only} stacks={copiesOf ? copiesOf(only) : [...stacksOfPrinting(library, only)]} prices={prices} />}
      <p className="card-summary-line">{cardLine(library, card)}</p>
      {text ? <p className="card-summary-text">{text}</p> : isLoading && <span className="card-summary-bones"><Bone className="card-summary-bone" /><Bone className="card-summary-bone" /><Bone className="card-summary-bone" /></span>}
    </>
  );
}

function Printing({ library, printing, stacks, prices }: { library: Library; printing: number; stacks: readonly number[]; prices: boolean }) {
  const { quantity } = library.stacks;
  const own = stacks.filter((stack) => quantity[stack]! > 0).toSorted((a, b) => quantity[b]! - quantity[a]!);
  const copies = own.reduce((sum, stack) => sum + quantity[stack]!, 0);
  const price = printingPrice(library, printing);
  return (
    <>
      <p className="card-summary-which"><Which library={library} printing={printing} /></p>
      <Owned library={library} stacks={own} prices={prices} />
      {own.length > 0 && (
        <ul>
          {own.slice(0, MOST).map((stack) => {
            const { condition, language, storage, position, ...edition } = traitsOf(library, stack);
            return (
              <li key={stack}>
                <span>
                  {quantity[stack]} × {[library.stacks.code[stack] !== library.printings.code[printing] && library.stacks.code[stack], condition.label, language.label, editionOf(edition)?.name].filter(Boolean).join(", ")}
                  <small>{storage ? [storage, position && positionWords(position)].filter(Boolean).join(", ") : "No storage"}</small>
                </span>
              </li>
            );
          })}
          {own.length > MOST && <li>+ {own.length - MOST} more</li>}
        </ul>
      )}
      {prices && hasAmount(price) && <p><Price price={price} narrow />{copies > 1 && " each"}{price.date && <small> {longDate(price.date)}</small>}</p>}
    </>
  );
}

function Printings({ library, card, all, owned, prices }: { library: Library; card: number; all: readonly number[]; owned: readonly number[]; prices: boolean }) {
  const { printings, stacks, storages } = library;
  const own = owned.flatMap((printing) => [...stacksOfPrinting(library, printing)]).filter((stack) => stacks.quantity[stack]! > 0);
  const places = [...new Set(own.map((stack) => storages[stacks.storage[stack]!]?.name ?? "no storage"))];
  const days = owned.map((printing) => printings.priceDate[printing]).filter((day) => day !== null && day !== undefined).toSorted();
  const dates = pricesWords(days[0], days.at(-1));
  const largest = owned.toSorted((a, b) => copiesOfPrinting(library, b) - copiesOfPrinting(library, a));
  const cheapest = printingPrice(library, openPrinting(library, card));
  return (
    <>
      <Owned library={library} stacks={own} prices={prices} />
      {owned.length > 0 && (
        <ul>
          {largest.slice(0, MOST).map((printing) => {
            const price = printingPrice(library, printing);
            return (
              <li key={printing}>
                <span>
                  {copiesOfPrinting(library, printing)} × <Which library={library} printing={printing} />
                </span>
                {prices && hasAmount(price) && <Price price={price} narrow />}
              </li>
            );
          })}
          {owned.length > MOST && <li>+ {owned.length - MOST} more</li>}
        </ul>
      )}
      {places.length > 0 && <p>In {places.slice(0, MOST).join(", ")}{places.length > MOST && ` and ${places.length - MOST} more`}{prices && dates && <small className="card-summary-day">{dates}</small>}</p>}
      {owned.length === 0 && all.length > 0 && <p>{all.length} printings{prices && hasAmount(cheapest) && <>, <Price price={{ ...cheapest, from: true }} narrow /></>}</p>}
    </>
  );
}

function Which({ library: { printings, rarities, sets }, printing }: { library: Library; printing: number }) {
  const rarity = rarities[printings.rarity[printing]!]!;
  return <>{printings.code[printing]}{rarity.known && `, ${rarity.label}`}<small>{sets[printings.set[printing]!]?.name}</small></>;
}

/** How many, and what they are worth together. */
function Owned({ library: { printings, stacks }, stacks: own, prices }: { library: Library; stacks: readonly number[]; prices: boolean }) {
  const sum = new ValueSum();
  let copies = 0;
  for (const stack of own) {
    const [printing, quantity] = [stacks.printing[stack]!, stacks.quantity[stack]!];
    copies += quantity;
    sum.add(printings.cents[printing]!, printings.priceState[printing]!, quantity);
  }
  if (copies === 0) return <h3>You have no copy</h3>;
  return <h3>You own {copies}{prices && copies > 1 && sum.value.amount > 0 && <>, worth <PriceTotal total={sum.value} /></>}</h3>;
}
