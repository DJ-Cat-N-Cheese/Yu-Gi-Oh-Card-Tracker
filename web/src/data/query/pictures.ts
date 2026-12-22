import type { components } from "../../api/schema";

type Schemas = components["schemas"];
export type ExactPrinting = Pick<Schemas["RealPicture"], "set_code" | "rarity" | "language" | "first_edition" | "image_id">;
export type PictureOverview = Schemas["PictureOverview"];
export type CardPictures = Schemas["CardPictures"];
export type CardScan = Schemas["CardScan"];

/**
 * The rules for pictures. Every list and page asks here.
 *
 * 1. An own scan is never the picture that opens, and never on a tile unless the owner chose "My scans".
 * 2. A card shows its catalog picture. A printing shows only pictures of exactly this printing: set code with its
 *    region, rarity, language, edition and artwork. Without one the catalog picture stands in, never a similar one.
 */

const isKnown = (value: unknown): boolean => value !== null && value !== undefined;

/** Unknown is never equal: a scan whose edition nobody knows is not a picture of this printing. */
export function samePrinting(one: ExactPrinting, other: ExactPrinting, mainImage: number): boolean {
  return (
    one.set_code.toUpperCase() === other.set_code.toUpperCase() &&
    one.rarity.toLowerCase() === other.rarity.toLowerCase() &&
    isKnown(one.language) &&
    one.language === other.language &&
    isKnown(one.first_edition) &&
    one.first_edition === other.first_edition &&
    (one.image_id ?? mainImage) === (other.image_id ?? mainImage)
  );
}

export type Picture =
  | { kind: "catalog"; picture: number; source: string | null; page: string | null; credit: string | null }
  | { kind: "real"; picture: number; printing: ExactPrinting }
  | { kind: "scan"; scan: string; printing: ExactPrinting; poor: boolean };

/** The large picture: of the printing if one is chosen, else of the card. Never a scan, never a real picture. */
export function openingPicture(pictures: CardPictures, printing?: ExactPrinting): number {
  const main = pictures.catalog[0]?.picture_id ?? pictures.card_id;
  if (!printing) return main;
  const image = printing.image_id ?? main;
  const corrected = pictures.confirmed.find(
    (one) => sameLine(one, printing) && (one.image_id ?? main) === image,
  );
  return corrected?.picture_id ?? image;
}

/** A correction of the artwork holds for all languages and editions of a printing in the catalog. */
const sameLine = (one: { set_code: string; rarity: string }, printing: ExactPrinting): boolean =>
  one.set_code.toUpperCase() === printing.set_code.toUpperCase() && one.rarity.toLowerCase() === printing.rarity.toLowerCase();

/**
 * The gallery, the picture that opens first. Without a printing: every artwork and every picture of the card. With
 * one: its catalog picture, then the real pictures and scans of exactly this printing.
 */
export function gallery(pictures: CardPictures, printing?: ExactPrinting): Picture[] {
  const opening = openingPicture(pictures, printing);
  const main = pictures.catalog[0]?.picture_id ?? pictures.card_id;
  const known = pictures.catalog.map((one): Picture => ({
    kind: "catalog",
    picture: one.picture_id,
    source: one.source ?? null,
    page: one.page ?? null,
    credit: one.credit ?? null,
  }));
  const first = known.find((one) => one.kind === "catalog" && one.picture === opening) ?? {
    kind: "catalog" as const,
    picture: opening,
    source: null,
    page: null,
    credit: null,
  };
  const wanted = (one: ExactPrinting): boolean => !printing || samePrinting(one, printing, main);
  return [
    first,
    ...(printing ? [] : known.filter((one) => one !== first)),
    ...pictures.real
      .filter((one) => wanted(one) && one.picture_id !== opening)
      .map((one): Picture => ({ kind: "real", picture: one.picture_id, printing: one })),
    ...pictures.scans.flatMap((scan): Picture[] =>
      scan.state === "assigned" && scan.printing && wanted(scan.printing)
        ? [{ kind: "scan", scan: scan.scan_id, printing: scan.printing, poor: scan.quality === "poor" }]
        : [],
    ),
  ];
}

export interface TilePicture {
  picture: number;
  /** True: a photo or scan of this printing, on which foil may show. */
  real: boolean;
}

/**
 * The picture on a tile ("Best match"). `printings` are the exact printings the tile stands for: its one stack, or
 * those of all copies on it. A real picture is shown only if it is right for every one of them.
 */
export function tilePicture(overview: PictureOverview | undefined, card: number, image: number, mainImage: number, printings: readonly ExactPrinting[]): TilePicture {
  const [first] = printings;
  if (!overview || !first) return { picture: image, real: false };
  const real = overview.real.find(
    (one) => one.card_id === card && printings.every((printing) => samePrinting(one, printing, mainImage)),
  );
  if (real) return { picture: real.picture_id, real: true };
  const confirmed = overview.confirmed.find(
    (one) => one.card_id === card && sameLine(one, first) && (one.image_id ?? mainImage) === image,
  );
  return { picture: confirmed?.picture_id ?? image, real: false };
}

/** Own scans of the printings on a tile, for its camera mark. */
export function scansOf(overview: PictureOverview | undefined, card: number, mainImage: number, printings: readonly ExactPrinting[]): { scans: number; poor: number } {
  const sum = { scans: 0, poor: 0 };
  for (const one of overview?.scans ?? []) {
    if (one.card_id === card && printings.some((printing) => samePrinting(one, printing, mainImage))) {
      sum.scans += one.scans;
      sum.poor += one.poor;
    }
  }
  return sum;
}
