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
  const hand = mulligan(drawOne(newHand(deck)));
  expect(inHand(hand)).toHaveLength(6);
  expect(hand.mulligans).toBe(1);
  expect(new Set(hand.order).size).toBe(40);
});

test("every order can come, each from one series of numbers", () => {
  const orders = new Set<string>();
  for (const a of [0, 1, 2]) for (const b of [0, 1]) {
    const numbers = [a, b];
    orders.add(shuffled([1, 2, 3], () => numbers.shift()!).join());
  }
  expect(orders.size).toBe(6);
});
