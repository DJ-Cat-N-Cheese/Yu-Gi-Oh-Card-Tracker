import { expect, test } from "vitest";

import { drawOne, inHand, leftInDeck, mulligan, newHand, shuffled } from "./testHand";

const deck = Array.from({ length: 40 }, (_, card) => card);

test("a hand has five cards of the deck, and the deck stays as it is", () => {
  const hand = newHand(deck);
  expect(inHand(hand)).toHaveLength(5);
  expect(leftInDeck(hand)).toBe(35);
  expect([...hand.order].toSorted((a, b) => a - b)).toEqual(deck);
});

test("drawing stops at the end of the deck", () => {
  let hand = newHand([1, 2, 3]);
  expect(inHand(hand)).toHaveLength(3);
  hand = drawOne(hand);
  expect(leftInDeck(hand)).toBe(0);
  expect(inHand(newHand([]))).toEqual([]);
});

test("a mulligan draws as many cards as lay on the hand", () => {
  const hand = mulligan(drawOne(newHand(deck)), deck);
  expect(inHand(hand)).toHaveLength(6);
  expect(hand.mulligans).toBe(1);
  expect(new Set(hand.order).size).toBe(40);
});

test("a number repeats its shuffle", () => {
  const hand = newHand(deck);
  expect(newHand(deck, hand.seed)).toEqual(hand);
  expect(newHand(deck, 1).order).not.toEqual(newHand(deck, 2).order);
});

test("every order comes about equally often", () => {
  const times = new Map<string, number>();
  for (let seed = 0; seed < 6000; seed++) {
    const order = shuffled([1, 2, 3], seed).join();
    times.set(order, (times.get(order) ?? 0) + 1);
  }
  expect(times.size).toBe(6);
  for (const count of times.values()) expect(Math.abs(count - 1000)).toBeLessThan(150);
});
