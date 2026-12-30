import { queryOptions, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { api, take } from "../../api/client";
import { useChange } from "../../data/change";
import { keyOf } from "../../data/collectionChange";
import { stacksOfCard } from "../../data/copies";
import { printingOfStack } from "../../data/exactPrinting";
import type { Library } from "../../data/library";
import { type CardScan, type Picture, samePrinting } from "../../data/query/pictures";
import { sayUndoable } from "../../data/undo";
import { say } from "../../ui/say";
import { useArrived } from "../../ui/useArrived";
import { useLate } from "../../ui/useLate";

const LATE_MS = 2000;

/** Every picture of a card: artworks, real pictures and own scans. Loaded again when a scan or a copy changes. */
export const cardPicturesQuery = (cardId: number) =>
  queryOptions({
    queryKey: ["images", "card", cardId],
    queryFn: ({ signal }) => take(api.GET("/api/v1/card-pictures/{card_id}", { params: { path: { card_id: cardId } }, signal })),
  });

/**
 * The same with the word whether it is known what there is: small pictures that come later push away what stands below
 * them. After a failed try, or without a connection, nobody waits any longer, and also not for an answer that is late:
 * then they have a place of their own from there on, `isLate`.
 */
export function useCardPictures(cardId: number) {
  const { data, isError, isLoading, failureCount, refetch } = useQuery(cardPicturesQuery(cardId));
  const isWaiting = isLoading && failureCount === 0;
  const late = useLate(isWaiting, LATE_MS);
  const [wasLate, setWasLate] = useState(false); // stays, but only an answer that really was late sets it
  if (late && !wasLate) setWasLate(true);
  const isLate = late || wasLate;
  return { data, isError, refetch, isLate, arrived: useArrived(isWaiting && !isLate) };
}

export const scanPicture = (id: string, size: "small" | "full" = "full"): string => `/api/v1/card-scans/${id}/picture?size=${size}`;
export const scanDownload = (id: string): string => `/api/v1/card-scans/${id}/picture?download=true`;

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

/** Of a moment, or of a day without a time, which is the same day everywhere. */
export const dayText = (at: string): string => day.format(new Date(at.length === 10 ? `${at}T00:00` : at));

const DEPARTED: Record<NonNullable<CardScan["departure"]>["how"], string> = { sold: "Sold", lost: "Lost", damaged: "Damaged", given_away: "Given away", removed: "Removed" };
/** `Sold`, if the copies on a scan are not here any more. Without a sale or loss that is known: `Removed`. */
export const departed = ({ departure, link }: CardScan): string | undefined => (departure ? DEPARTED[departure.how] : link?.gone_at ? DEPARTED.removed : undefined);
/** `Sold on 21 Dec 2026` */
export function departedOn(scan: CardScan): string | undefined {
  const word = departed(scan);
  return word && `${word} on ${dayText(scan.departure?.date ?? scan.link!.gone_at!)}`;
}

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
      const tell = (text: string) => (undoId ? sayUndoable(text, () => void takeBack(undoId)) : void say(text));
      if (action.do === "delete") tell(action.scan.source_file ? "Scan hidden. Its file stays" : `Scan deleted. Kept for ${KEPT_DAYS} days under “Deleted scans”`);
      else if (action.do === "link") tell(action.file ? `Scan moved to ${action.to}` : "Scan belongs to no copy now");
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

/** The scans of these copies: those linked to them, and those of exactly their printing that belong to no copy. */
export function scansOfStack(library: Library, file: string, scans: readonly CardScan[], stack: number): { count: number; poor: boolean } {
  const main = library.cards.images[library.printings.card[library.stacks.printing[stack]!]!]![0] ?? 0;
  const own = printingOfStack(library, stack);
  const mine = scans.filter((scan) => (scan.link
    ? stackOfScan(library, file, scan, [stack]) !== undefined
    : scan.printing !== null && scan.printing !== undefined && samePrinting(scan.printing, own, main)));
  return { count: mine.length, poor: mine.some(({ quality }) => quality === "poor") };
}

/** Where a copy is in this library, by `keyOf`. */
export const stackWithKey = (library: Library, card: number, key: string): number | undefined =>
  stacksOfCard(library, card).find((stack) => library.collection && keyOf(library.collection, stack) === key);
