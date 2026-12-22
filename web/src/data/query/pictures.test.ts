import { describe, expect, test } from "vitest";

import { type CardPictures, type CardScan, type ExactPrinting, gallery, openingPicture, type PictureOverview, samePrinting, scansOf, tilePicture } from "./pictures";

const ENGLISH: ExactPrinting = { set_code: "AAA-EN001", rarity: "Ultra Rare", language: "EN", first_edition: true, image_id: 1 };
/** Each differs from the one above in exactly one thing a card can differ in. */
const OTHERS: [string, Partial<ExactPrinting>][] = [
  ["language", { language: "DE" }],
  ["region of the code", { set_code: "AAA-DE001" }],
  ["rarity", { rarity: "Secret Rare" }],
  ["edition", { first_edition: false }],
  ["artwork", { image_id: 11 }],
  ["set", { set_code: "BBB-EN001" }],
  ["unknown edition", { first_edition: null }],
  ["unknown language", { language: null }],
];
const scan = (id: string, printing: ExactPrinting | null, more: Partial<CardScan> = {}): CardScan => ({
  scan_id: id, card_id: 1, state: printing ? "assigned" : "open", printing, sha256: id, decided_by: "scanner", reasons: [], suggestions: [], link_unclear: false, ...more,
});
const card = (more: Partial<CardPictures> = {}): CardPictures => ({
  card_id: 1, catalog: [{ picture_id: 1, source: "ygoprodeck", photo: false }, { picture_id: 11, photo: false }], real: [], confirmed: [], scans: [], open_scans: 0, deleted_scans: [], ...more,
});
const overview = (more: Partial<PictureOverview>): PictureOverview => ({ real: [], confirmed: [], photos: [], neutral: [], scans: [], open_scans: 0, damaged_scans: 0, ...more });

describe("exactly the same printing", () => {
  test.each(OTHERS)("another %s is another printing", (_, change) => {
    const other = { ...ENGLISH, ...change };
    expect(samePrinting(ENGLISH, other, 1)).toBe(false);
    expect(samePrinting(other, ENGLISH, 1)).toBe(false);
  });

  test("the main artwork is the same whether it is named or not", () => {
    expect(samePrinting(ENGLISH, { ...ENGLISH, image_id: null }, 1)).toBe(true);
    expect(samePrinting({ ...ENGLISH, image_id: 11 }, { ...ENGLISH, image_id: null }, 1)).toBe(false);
  });

  test("two unknown editions are not the same", () => {
    const unknown = { ...ENGLISH, first_edition: null };
    expect(samePrinting(unknown, unknown, 1)).toBe(false);
  });
});

describe("the card page", () => {
  const all = card({
    real: [{ ...ENGLISH, card_id: 1, picture_id: 77 }, { ...ENGLISH, language: "DE", set_code: "AAA-DE001", card_id: 1, picture_id: 78 }],
    scans: [scan("a", ENGLISH), scan("b", { ...ENGLISH, first_edition: false }, { quality: "poor" }), scan("c", null)],
  });

  test("a scan never opens, whatever else there is", () => {
    for (const printing of [undefined, ENGLISH, { ...ENGLISH, image_id: 11 }]) {
      expect(gallery(all, printing)[0]!.kind).toBe("catalog");
      expect(gallery(card({ catalog: [], scans: [scan("a", ENGLISH)] }), printing)[0]!.kind).toBe("catalog");
    }
  });

  test("by card: every artwork and every picture, but none whose printing is not known", () => {
    expect(gallery(all).map((one) => (one.kind === "scan" ? one.scan : one.picture))).toEqual([1, 11, 77, 78, "a", "b"]);
  });

  test("by printing: only pictures of exactly this printing", () => {
    expect(gallery(all, ENGLISH).map((one) => (one.kind === "scan" ? one.scan : one.picture))).toEqual([1, 77, "a"]);
    expect(gallery(all, { ...ENGLISH, rarity: "Rare" })).toHaveLength(1);
    expect(gallery(all, { ...ENGLISH, image_id: 11 }).map((one) => one.kind === "catalog" && one.picture)).toEqual([11]);
  });

  test("a corrected artwork opens instead of the one the catalog names", () => {
    const corrected = card({ confirmed: [{ card_id: 1, set_code: "AAA-EN001", rarity: "Ultra Rare", image_id: 1, picture_id: 11 }] });
    expect(openingPicture(corrected, ENGLISH)).toBe(11);
    expect(openingPicture(corrected, { ...ENGLISH, rarity: "Rare" })).toBe(1);
    expect(openingPicture(corrected)).toBe(1);
  });
});

/** As the server sends it (`test_a_photo_is_named_with_its_printing` in tests/test_pictures_api.py): the photo has the
 *  number of the artwork the catalog gives this printing. */
describe("an artwork of the catalog that is a photo of one printing", () => {
  const OF = { ...ENGLISH, image_id: 11 };
  const photographed = card({
    catalog: [{ picture_id: 1, photo: false }, { picture_id: 11, photo: true, shows: OF }],
    real: [{ ...OF, card_id: 1, picture_id: 11 }],
  });
  const others = [{ ...OF, first_edition: false }, { ...OF, language: "DE", set_code: "AAA-DE001" }];

  test("opens for its printing, and as a photo", () => {
    expect(gallery(photographed, OF)).toEqual([{ kind: "real", picture: 11, printing: expect.objectContaining(OF) }]);
  });
  test.each(others)("stands for no other one: %o", (printing) => {
    expect(openingPicture(photographed, printing)).toBe(1);
    expect(gallery(photographed, printing).map((one) => one.kind)).toEqual(["catalog"]);
    expect(tilePicture(overview({ real: photographed.real, photos: [11] }), 1, 11, 1, [printing])).toEqual({ picture: 1, real: false });
  });
  test("stands for no other one either if it is the main picture and the card has a neutral one", () => {
    const main = overview({ real: photographed.real, photos: [11], neutral: [{ card_id: 1, picture_id: 1 }] });
    expect(tilePicture(main, 1, 11, 11, [])).toEqual({ picture: 1, real: false }); // the view by card
    for (const printing of others) expect(tilePicture(main, 1, 11, 11, [printing])).toEqual({ picture: 1, real: false });
    expect(tilePicture(main, 1, 11, 11, [OF])).toEqual({ picture: 11, real: true });
    expect(tilePicture(main, 2, 11, 11, [others[0]!]).picture).toBe(11); // nothing else is there
  });
  test("is there once in the view by card, and never opens it", () => {
    expect(gallery(photographed).map((one) => one.kind !== "scan" && [one.kind, one.picture])).toEqual([["catalog", 1], ["real", 11]]);
    const first = card({ ...photographed, catalog: photographed.catalog.toReversed() });
    expect(openingPicture(first)).toBe(1);
  });
  test("says what it shows if there is nothing else", () => {
    const alone = card({ catalog: [{ picture_id: 11, photo: true, shows: OF }], real: photographed.real });
    expect(gallery(alone, others[0])[0]).toMatchObject({ kind: "catalog", picture: 11, photo: true, shows: OF });
  });
});

describe("a tile", () => {
  const known = overview({
    real: [{ ...ENGLISH, card_id: 1, picture_id: 77 }],
    scans: [{ ...ENGLISH, card_id: 1, scans: 2, poor: 1, scan_id: "s" }, { ...ENGLISH, language: "DE", card_id: 1, scans: 4, poor: 0, scan_id: "s" }],
  });

  test("shows a real picture only if it is right for all copies on it", () => {
    expect(tilePicture(known, 1, 1, 1, [ENGLISH])).toEqual({ picture: 77, real: true });
    expect(tilePicture(known, 1, 1, 1, [ENGLISH, { ...ENGLISH, first_edition: false }])).toEqual({ picture: 1, real: false });
    expect(tilePicture(known, 2, 5, 5, [ENGLISH])).toEqual({ picture: 5, real: false });
    expect(tilePicture(known, 1, 1, 1, [])).toEqual({ picture: 1, real: false }); // the view by card
    expect(tilePicture(undefined, 1, 1, 1, [ENGLISH])).toEqual({ picture: 1, real: false });
  });

  test.each(OTHERS)("another %s gets the catalog picture and no camera mark", (_, change) => {
    const other = { ...ENGLISH, ...change };
    expect(tilePicture(known, 1, other.image_id ?? 1, 1, [other]).real).toBe(false);
    if (change.language !== "DE") expect(scansOf(known, 1, 1, [other])).toEqual({ scans: 0, poor: 0 });
  });

  test("counts the scans of all copies on it", () => {
    expect(scansOf(known, 1, 1, [ENGLISH, { ...ENGLISH, language: "DE" }])).toEqual({ scans: 6, poor: 1 });
    expect(scansOf(known, 1, 1, [ENGLISH])).toEqual({ scans: 2, poor: 1 });
    expect(scansOf(undefined, 1, 1, [ENGLISH])).toEqual({ scans: 0, poor: 0 });
  });
});
