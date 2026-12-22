export const HAND = 5;

/** The hand lies at the start of `order`; the deck itself is never changed. */
export interface TestHand {
  order: readonly number[];
  drawn: number;
  mulligans: number;
}

/** Every order is equally likely. `random` gives a whole number from 0 to below its argument. */
export function shuffled(cards: readonly number[], random: (below: number) => number = randomBelow): number[] {
  const order = [...cards];
  for (let last = order.length - 1; last > 0; last--) {
    const other = random(last + 1);
    [order[last], order[other]] = [order[other]!, order[last]!];
  }
  return order;
}

/** Without the slight preference for small numbers that a plain remainder would have. */
function randomBelow(below: number): number {
  const most = Math.floor(2 ** 32 / below) * below;
  const number = new Uint32Array(1);
  do crypto.getRandomValues(number);
  while (number[0]! >= most);
  return number[0]! % below;
}

export function newHand(main: readonly number[], random?: (below: number) => number): TestHand {
  return { order: shuffled(main, random), drawn: Math.min(HAND, main.length), mulligans: 0 };
}

export const drawOne = (hand: TestHand): TestHand => ({ ...hand, drawn: Math.min(hand.drawn + 1, hand.order.length) });

/** The hand goes back, the deck is shuffled, and the same number of cards is drawn. */
export const mulligan = (hand: TestHand, random?: (below: number) => number): TestHand => ({
  order: shuffled(hand.order, random),
  drawn: hand.drawn,
  mulligans: hand.mulligans + 1,
});

export const inHand = (hand: TestHand): readonly number[] => hand.order.slice(0, hand.drawn);
export const leftInDeck = (hand: TestHand): number => hand.order.length - hand.drawn;
