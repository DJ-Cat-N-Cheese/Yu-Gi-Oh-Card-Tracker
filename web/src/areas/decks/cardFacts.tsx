import { useQuery } from "@tanstack/react-query";

import { manifestQuery, textsQuery } from "../../data/catalog";
import { copyWords, stacksOfCard } from "../../data/copies";
import { entryOf, groupOf, type Library, printingName, printingPrice, traitsOf } from "../../data/library";
import { Price } from "../../ui/Price";
import { useMedia } from "../../ui/useMedia";

/** `Effect Monster, DARK, Dragon, Level 4, ATK 1800, DEF 1000`, and the text of the card. */
export function useCardFacts(library: Library, passcode: number): { card: number | undefined; line: string; text: string | undefined } {
  const card = library.cardOf.get(passcode);
  const version = useQuery(manifestQuery).data?.catalog.version;
  const texts = useQuery({ ...textsQuery(version ?? ""), enabled: version !== undefined && card !== undefined }).data;
  if (card === undefined) return { card, line: "", text: undefined };
  const { cards } = library;
  const line = [
    cards.type[card], cards.attribute[card], cards.race[card], cards.level[card] ? `Level ${cards.level[card]}` : "", cards.link[card] ? `Link ${cards.link[card]}` : "",
    cards.attack[card] === null ? "" : `ATK ${strength(cards.attack[card])}`, cards.defense[card] === null ? "" : `DEF ${strength(cards.defense[card])}`,
  ].filter(Boolean).join(", ");
  return { card, line, text: texts?.text[card] ?? undefined };
}

const strength = (value: number | null | undefined) => (value === -1 ? "?" : value);

/** The printing with the lowest price; -1 if none has one. */
export function cheapestPrinting(library: Library, card: number): number {
  const { cents } = library.printings;
  return [...groupOf(library.printingsOfCard, card)].reduce((best, printing) => (cents[printing]! >= 0 && (best < 0 || cents[printing]! < cents[best]!) ? printing : best), -1);
}

/** The copies the owner has, where they are and what each is worth, then the cheapest printing there is. `most`: this many lines at most. */
export function CopiesAndPrices({ library, card, counting, most = Infinity }: { library: Library; card: number | undefined; counting: boolean; most?: number }) {
  const { stacks } = library;
  const own = card === undefined ? [] : stacksOfCard(library, card).filter((stack) => stacks.quantity[stack]! > 0);
  const owned = own.reduce((sum, stack) => sum + stacks.quantity[stack]!, 0);
  const cheapest = card === undefined ? -1 : cheapestPrinting(library, card);
  const { code, rarity } = cheapest < 0 ? { code: "", rarity: "" } : printingName(library, cheapest);
  return (
    <>
      {counting && <h3>{owned > 0 ? `You own ${owned}` : "You have no copy of this card"}</h3>}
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

/** What tells the hint which card this is. Without a mouse, `name` is the tooltip of a finger that is held on it. */
export function useHinted(): (passcode: number, name?: string) => { "data-card"?: number; "data-tip"?: string | undefined } {
  const mouse = useMedia("(hover: hover)");
  return (passcode, name) => (mouse ? { "data-card": passcode } : { "data-tip": name });
}
