import type { Item } from "../../data/scan";

/** `person_revision`: the revision of the last change by a person. */
export type ReadItem = Pick<Item, "revision" | "state" | "person_revision">;

/** The last change came from the scanner, not from a person. */
export const isByScanner = ({ revision, person_revision: person }: ReadItem): boolean => revision > person;

/** The scanner read the card once more since it was shown. That waits for a press; what a person changed is shown at once. */
export const isReadLater = (shown: ReadItem, now: ReadItem): boolean =>
  shown.state !== "reading" && now.revision > shown.revision && now.person_revision <= shown.revision;
