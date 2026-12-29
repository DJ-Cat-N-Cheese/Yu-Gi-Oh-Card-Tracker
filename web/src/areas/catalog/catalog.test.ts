import { expect, test } from "vitest";

import { type Card, changesOf, findPrinting, imagesOf, keptWords, nameOf, type OwnCard, ownWords, readValue, valueText, wrongField } from "./data";

const printing = (variant_id: string, set_code: string, set_rarity: string, card_image_id?: number) => ({ variant_id, set_code, set_rarity, set_name: "Alpha", card_image_id });
const card = (sets: object[] = []) => ({ id: 7, name: "Oracle", type: "Effect Monster", frameType: "effect", desc: "Text", atk: -1, def: null, typeline: ["Dragon", "Effect"], card_images: [{ id: 7 }, { id: 8 }], card_sets: sets }) as unknown as Card;

const own = (more: Partial<OwnCard>) => ownWords({ card_id: 1, name: "Oracle", image_id: null, is_own: false, deleted: false, fields: [], added: 0, edited: 0, removed: 0, ...more });

test("? is a value of its own, nothing is none, and anything else is no number", () => {
  expect(["", " ? ", "0", "2500", "a lot", "1.5", "-1"].map(readValue)).toEqual([null, -1, 0, 2500, undefined, undefined, undefined]);
  expect([null, undefined, -1, 0].map(valueText)).toEqual(["", "", "?", "0"]);
  expect([wrongField("atk", "x"), wrongField("name", " "), wrongField("archetype", "")]).toEqual(["Enter a number, ? or nothing.", "Enter the name.", undefined]);
  expect([wrongField("level", "99"), wrongField("linkval", "9"), wrongField("scale", "13"), wrongField("atk", "5000")]).toEqual(["Enter a number from 0 to 13.", "Enter a number from 0 to 8.", undefined, undefined]);
});

test("only what is different is sent", () => {
  expect(changesOf(card(), { name: "Oracle ", atk: "?", def: "", typeline: "Dragon,Effect" })).toEqual({});
  expect(changesOf(card(), { atk: "", def: "0", desc: "", archetype: "Owl", typeline: "Dragon" })).toEqual({ atk: null, def: 0, desc: "", archetype: "Owl", typeline: ["Dragon"] });
});

test("a printing is found by its name; the artwork decides only between alike ones", () => {
  const [first, second, other] = [printing("a", "ALP-EN001", "Rare", 7), printing("b", "ALP-EN001", "Rare", 8), printing("c", "ALP-EN002", "Rare", 9)];
  const both = card([first!, second!, other!]);
  for (const one of both.card_sets) expect(findPrinting(both, nameOf(both, one))).toBe(one);
  expect(findPrinting(both, "code=alp-en002&rarity=rare")).toBe(both.card_sets[2]); // its artwork is not named, but it is the only one
  expect(findPrinting(card([second!, printing("d", "ALP-EN001", "Rare", 9)]), "code=ALP-EN001&rarity=Rare")).toBeUndefined();
  expect(imagesOf(both)).toEqual([7, 8, 9]);
});

test("what was changed by hand, in words", () => {
  expect(own({ fields: ["desc", "atk"], added: 2, removed: 1 })).toBe("Text, ATK, 2 printings added, 1 printing deleted");
  expect(own({ is_own: true, added: 1 })).toBe("Own card, 1 printing added");
  expect(own({ deleted: true, removed: 3 })).toBe("Deleted");
});

const kept = (kind: "field_edits" | "missing_locally" | "variant_adds", more = {}) => keptWords({ kind, card_id: 1, name: "Oracle", is_kept: true, fields: [], ...more });
test("what was taken over from the old version stands beside the source", () => {
  expect(kept("variant_adds", { set_code: "A-EN1", set_rarity: "Rare" })).toBe("A-EN1, Rare");
  expect(kept("field_edits", { fields: [{ field: "atk", mine: 1200, source: 1300 }, { field: "desc", mine: "a".repeat(50), source: "b" }] })).toBe("ATK 1200, the source has 1300 · Text");
  expect(kept("missing_locally", { fields: [{ field: "archetype", mine: "", source: "Owl" }] })).toBe("Archetype");
});
