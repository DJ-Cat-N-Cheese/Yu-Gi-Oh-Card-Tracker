import { expect, test } from "vitest";

import { onePerLine } from "./printings";

const wordsOf = ({ words }: { words: string }) => words;

test("printings that read the same are one line, and the chosen one stays in the list", () => {
  const [english, german, rare] = [{ id: "EN", words: "DS1-DE001, Common" }, { id: "DE", words: "DS1-DE001, Common" }, { id: "R", words: "DS1-DE001, Rare" }] as const;
  expect(onePerLine([english, german, rare], wordsOf, undefined)).toEqual([english, rare]);
  expect(onePerLine([english, german, rare], wordsOf, german)).toEqual([german, rare]);
});
