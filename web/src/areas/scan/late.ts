import type { Item } from "../../data/scan";

/** `person_revision`: the revision of the last change by a person. A server that does not read cards again leaves it out. */
export type ReadItem = Pick<Item, "revision" | "state"> & { person_revision?: number | null | undefined };

/** The last change came from the scanner, not from a person. */
export const isByScanner = ({ revision, person_revision: person }: ReadItem): boolean => typeof person === "number" && revision > person;

/** The scanner read the card once more since it was shown. That waits for a press; what a person changed is shown at once. */
export const isReadLater = (shown: ReadItem, now: ReadItem): boolean =>
  (shown.state as string) !== "reading" && now.revision > shown.revision && typeof now.person_revision === "number" && now.person_revision <= shown.revision;
