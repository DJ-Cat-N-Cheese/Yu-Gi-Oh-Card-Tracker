import { expect, test } from "vitest";

import { decksAsked, setupFor } from "./data";
import type { Setup } from "./duel";

const decks = ["Azure Tide.ydk", "Locals/Lantern.ydk", "Old/2020/Dragons.ydk"].map((id) => ({ id, name: id, folder: undefined }));

test.each([
  ["", undefined, undefined],
  ["deck=Azure+Tide.ydk", "Azure Tide.ydk", undefined],
  ["deck=Azure+Tide.ydk&against=Locals/Lantern.ydk", "Azure Tide.ydk", "Locals/Lantern.ydk"],
  ["p1=Azure+Tide&p1_group=main&p2=Lantern.ydk&p2_group=Locals", "Azure Tide.ydk", "Locals/Lantern.ydk"],
  ["p2=Dragons&p2_group=Old/2020", undefined, "Old/2020/Dragons.ydk"],
])("the decks of %j", (address, deck, against) => {
  expect(decksAsked(new URLSearchParams(address))).toEqual({ deck, against });
});

test("the deck of the other side comes first, then the last game", () => {
  const alone: Setup = { you: { filename: "Azure Tide.ydk", folder: "main" }, other: null, first: "p1", view: "both" };
  expect(setupFor("Azure Tide.ydk", decks, alone, "Locals/Lantern.ydk")?.other).toEqual({ filename: "Lantern.ydk", folder: "Locals" });
  expect(setupFor("Azure Tide.ydk", decks, alone, "Gone.ydk")?.other).toBeNull();
  expect(setupFor("Azure Tide.ydk", decks, alone)?.other).toBeNull();
  expect(setupFor(undefined, decks, undefined, "Locals/Lantern.ydk")?.you).toEqual({ filename: "Azure Tide.ydk", folder: "main" });
});
