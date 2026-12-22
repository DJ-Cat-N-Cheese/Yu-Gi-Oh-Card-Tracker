import { queryOptions, useQueryClient } from "@tanstack/react-query";

import { api, take } from "../../api/client";
import { useChange } from "../../data/change";
import { keyOf } from "../../data/collectionChange";
import type { Library } from "../../data/library";
import { type CardScan, type ExactPrinting, type Picture } from "../../data/query/pictures";
import { splitSetCode } from "../../data/setCodes";
import { say } from "../../ui/say";

/** Every picture of a card: artworks, real pictures and own scans. Loaded again when a scan or a copy changes. */
export const cardPicturesQuery = (cardId: number) =>
  queryOptions({
    queryKey: ["images", "card", cardId],
    queryFn: ({ signal }) => take(api.GET("/api/v1/card-pictures/{card_id}", { params: { path: { card_id: cardId } }, signal })),
  });

export const scanPicture = (id: string, size: "small" | "full" = "full"): string => `/api/v1/card-scans/${id}/picture?size=${size}`;
export const scanDownload = (id: string): string => `/api/v1/card-scans/${id}/picture?download=true`;

/** The exact printing of a stack, as pictures are matched. */
export function printingOfStack(library: Library, stack: number): ExactPrinting {
  const { stacks, printings, rarities, languages } = library;
  const printing = stacks.printing[stack]!;
  return {
    set_code: stacks.code[stack]!,
    rarity: rarities[printings.rarity[printing]!]!.label,
    language: languages[stacks.language[stack]!]!,
    first_edition: stacks.firstEdition[stack]!,
    image_id: printings.image[printing]!,
  };
}

/** A line of the catalog nobody owns: the language its code names, and unlimited. */
export function printingOfCatalog(library: Library, printing: number): ExactPrinting {
  const { printings, rarities, vocabulary } = library;
  const code = printings.code[printing]!;
  const [, region] = splitSetCode(code, vocabulary.regions);
  return {
    set_code: code,
    rarity: rarities[printings.rarity[printing]!]!.label,
    language: vocabulary.regions[region] ?? "EN",
    first_edition: false,
    image_id: printings.image[printing]!,
  };
}

export const pictureId = (picture: Picture): string => (picture.kind === "scan" ? picture.scan : `${picture.kind} ${picture.picture}`);

/** The stack a scan is linked to, or undefined: none, sold, or in another collection. */
export function stackOfScan(library: Library, file: string | undefined, scan: CardScan, stacks: readonly number[]): number | undefined {
  const { collection } = library;
  if (!collection || !scan.link || scan.link.gone_at || scan.link.file !== file) return undefined;
  return stacks.find((stack) => keyOf(collection, stack) === scan.link!.key);
}

const day = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", year: "numeric" });
const shortDay = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short" });
const time = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit" });

/** `18 Dec 2026, 19:42`. For an old picture only the day of the file is known, and that is said. */
export function scanDate({ captured_at: at, date_from: from }: Pick<CardScan, "captured_at" | "date_from">): string {
  if (!at) return "Date unknown";
  const date = new Date(at);
  return from === "file" ? `File from ${day.format(date)}` : `${day.format(date)}, ${time.format(date)}`;
}
export const scanDay = ({ captured_at: at }: Pick<CardScan, "captured_at">, now = new Date()): string => {
  if (!at) return "No date";
  const date = new Date(at);
  return (date.getFullYear() === now.getFullYear() ? shortDay : day).format(date);
};

const KEPT_DAYS = 30;
/** The last day on which a deleted scan can be brought back. */
export function goneOn({ deleted_at: at }: Pick<CardScan, "deleted_at">): string {
  const date = new Date(at!);
  date.setDate(date.getDate() + KEPT_DAYS);
  return day.format(date);
}

export const dayText = (at: string): string => day.format(new Date(at));

export const POOR: Record<string, string> = { blurry: "Blurry", cut_off: "Cut off", too_bright: "Too bright" };

type ScanAction =
  | { do: "delete"; scan: CardScan }
  | { do: "bring-back"; scan: CardScan }
  | { do: "undo"; change: string }
  | { do: "link"; scan: CardScan; file: string | null; key: string | null; to: string };

/** Everything that can be done with a scan. Each has an Undo, so nothing asks first. */
export function useScanAction(onDone?: (action: ScanAction) => void) {
  const client = useQueryClient();
  const change = useChange({
    send: async (action: ScanAction, once): Promise<string | null> => {
      if (action.do === "undo") {
        await take(api.POST("/api/v1/card-scans/undo", { body: { correlation_id: action.change }, headers: once }));
        return null;
      }
      const where = { params: { path: { scan_id: action.scan.scan_id } }, headers: once };
      if (action.do === "bring-back") return (await take(api.POST("/api/v1/card-scans/{scan_id}/bring-back", where)), null);
      const saved = action.do === "delete"
        ? await take(api.DELETE("/api/v1/card-scans/{scan_id}", where))
        : await take(api.PUT("/api/v1/card-scans/{scan_id}/link", { ...where, body: { file: action.file, key: action.key, other_printing: true } }));
      return saved.undo_id ?? null;
    },
    refreshes: ["images"],
    onSaved: (undoId, action) => {
      const undo = undoId ? { undo: () => void takeBack(undoId) } : {};
      if (action.do === "delete") say(action.scan.source_file ? "Scan hidden. Its file stays." : `Scan deleted. Kept for ${KEPT_DAYS} days under “Deleted scans”.`, undo);
      else if (action.do === "link") say(action.file ? `Scan moved to ${action.to}` : "Scan belongs to no copy now", undo);
      else say(action.do === "undo" ? "Undone" : "Scan is back");
      onDone?.(action);
    },
  });
  /** Also after the page was left, so not through `change`. */
  const takeBack = async (id: string) => {
    try {
      await take(api.POST("/api/v1/card-scans/undo", { body: { correlation_id: id } }));
      say("Undone");
    } catch {
      say("Not undone. Look under “Deleted scans” or in History.", { bad: true });
    }
    void client.invalidateQueries({ queryKey: ["images"] });
  };
  return change;
}
