import { type CardSet, copiesOf, groupOf, type Library } from "../library";
import { fold } from "../text";
import { searchText, type ServerHits } from "./search";

const MOST_CARDS = 7;
const MOST_SETS = 4;

/** The few best cards and sets for the quick search. Of equal cards the owned ones come first. */
export function quickResults(library: Library, text: string, server?: ServerHits): { cards: { card: number; copies: number }[]; sets: CardSet[] } {
  const match = searchText(library, text, server);
  if (!match) return { cards: [], sets: [] };
  const owned = (card: number) => groupOf(library.printingsOfCard, card).reduce((copies, printing) => copies + copiesOf(library, printing), 0);
  // Copies are only counted for cards that can still make it into the list.
  const scores = [...match.score].filter((score) => score > 0).toSorted((a, b) => b - a);
  const least = scores[Math.min(MOST_CARDS, scores.length) - 1] ?? Infinity;
  const cards: { card: number; copies: number }[] = [];
  match.score.forEach((score, card) => {
    if (score > 0 && score >= least) cards.push({ card, copies: owned(card) });
  });
  const query = fold(text);
  const sets = query ? library.sets.filter((set) => fold(set.code) === query || fold(set.name).includes(query)) : [];
  return {
    cards: cards
      .toSorted((a, b) => match.score[b.card]! - match.score[a.card]! || b.copies - a.copies || library.cards.nameRank[a.card]! - library.cards.nameRank[b.card]!)
      .slice(0, MOST_CARDS),
    sets: sets.toSorted((a, b) => Number(fold(b.code) === query) - Number(fold(a.code) === query)).slice(0, MOST_SETS),
  };
}
