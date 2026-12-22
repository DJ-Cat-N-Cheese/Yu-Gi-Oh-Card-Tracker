export const HAND = 5;

/** The hand lies at the start of `order`; the deck itself is never changed. */
export interface TestHand {
  order: readonly number[];
  drawn: number;
  mulligans: number;
  /** The same deck with the same number is shuffled the same way. */
  seed: number;
}

export function newSeed(): number {
  return crypto.getRandomValues(new Uint32Array(1))[0]!;
}

/** Whole numbers from 0 to below the argument (mulberry32). */
function numbers(seed: number): (below: number) => number {
  let state = seed | 0;
  return (below) => {
    state = (state + 0x6d2b79f5) | 0;
    let mixed = Math.imul(state ^ (state >>> 15), 1 | state);
    mixed = (mixed + Math.imul(mixed ^ (mixed >>> 7), 61 | mixed)) ^ mixed;
    return Math.floor((((mixed ^ (mixed >>> 14)) >>> 0) / 2 ** 32) * below);
  };
}

export function shuffled(cards: readonly number[], seed: number): number[] {
  const order = [...cards];
  const next = numbers(seed);
  for (let last = order.length - 1; last > 0; last--) {
    const other = next(last + 1);
    [order[last], order[other]] = [order[other]!, order[last]!];
  }
  return order;
}

export function newHand(main: readonly number[], seed = newSeed()): TestHand {
  return { order: shuffled(main, seed), drawn: Math.min(HAND, main.length), mulligans: 0, seed };
}

export const drawOne = (hand: TestHand): TestHand => ({ ...hand, drawn: Math.min(hand.drawn + 1, hand.order.length) });

/** The hand goes back, the deck is shuffled, and the same number of cards is drawn. */
export const mulligan = (hand: TestHand, main: readonly number[], seed = newSeed()): TestHand => ({
  order: shuffled(main, seed),
  drawn: Math.min(hand.drawn, main.length),
  mulligans: hand.mulligans + 1,
  seed,
});

export const inHand = (hand: TestHand): readonly number[] => hand.order.slice(0, hand.drawn);
export const leftInDeck = (hand: TestHand): number => hand.order.length - hand.drawn;
