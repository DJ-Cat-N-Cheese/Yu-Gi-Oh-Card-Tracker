import { cardLine, useCardText } from "../../data/cardText";
import { copyWords, stacksOfCard } from "../../data/copies";
import { entryOf, groupOf, type Library, printingName, printingPrice, traitsOf } from "../../data/library";
import { Price } from "../../ui/Price";

/** Its kind and strength in a line, and the text of the card. */
export function useCardFacts(library: Library, passcode: number): { card: number | undefined; line: string; text: string | undefined } {
  const card = library.cardOf.get(passcode);
  const { text } = useCardText(library, card);
  return { card, line: card === undefined ? "" : cardLine(library, card), text };
}

/** The printing with the lowest price; -1 if none has one. */
export function cheapestPrinting(library: Library, card: number): number {
  const { cents } = library.printings;
  return [...groupOf(library.printingsOfCard, card)].reduce((best, printing) => (cents[printing]! >= 0 && (best < 0 || cents[printing]! < cents[best]!) ? printing : best), -1);
}

/** The copies the owner has, where they are and what each is worth, then the cheapest printing there is. `most`: this many lines at most. */
export function CopiesAndPrices({ library, card, counting, needed = 0, most = Infinity }: { library: Library; card: number | undefined; counting: boolean; needed?: number; most?: number }) {
  const { stacks } = library;
  const own = card === undefined ? [] : stacksOfCard(library, card).filter((stack) => stacks.quantity[stack]! > 0);
  const owned = own.reduce((sum, stack) => sum + stacks.quantity[stack]!, 0);
  const cheapest = card === undefined ? -1 : cheapestPrinting(library, card);
  const { code, rarity } = cheapest < 0 ? { code: "", rarity: "" } : printingName(library, cheapest);
  return (
    <>
      {counting && <h3>{owned > 0 ? `You own ${owned}` : "You have no copy of this card"}{needed > 0 && `, the deck needs ${needed}`}</h3>}
      {counting && own.length > 0 && (
        <ul className="decks-owned">
          {own.slice(0, most).map((stack) => (
            <li key={JSON.stringify(entryOf(library, stack))}>
              <span><b>{stacks.quantity[stack]}×</b> {stacks.code[stack]}, {copyWords(traitsOf(library, stack))}</span>
              <Price price={printingPrice(library, stacks.printing[stack]!)} narrow />
            </li>
          ))}
          {own.length > most && <li>And {own.length - most} more</li>}
        </ul>
      )}
      {card !== undefined && <p className="decks-cheapest"><span>{cheapest < 0 ? "Price" : `Cheapest: ${code}, ${rarity}`}</span><Price price={printingPrice(library, cheapest)} narrow /></p>}
    </>
  );
}

/** What tells the summary which card this is. `name` is the tooltip of a finger that is held on it. */
export const hinted = (passcode: number, name?: string): { "data-card": string; "data-tip": string | undefined } => ({ "data-card": `${passcode}`, "data-tip": name });
