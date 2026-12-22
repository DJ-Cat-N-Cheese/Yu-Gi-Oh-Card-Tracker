/** The report of the search for card pictures, as `/images/sync` gives it. */
export interface PictureReport {
  dry_run: boolean;
  images: { by_source: Record<string, number>; files_to_fetch: number; present_files: number } & Record<Counted, number>;
  printings: { by_source: Record<string, number>; art_mismatch?: number; unverified?: number; unmatched?: number; missing_reasons?: Record<string, number> } & Partial<Record<Counted, number>>;
  missing?: Entry[];
  ambiguous?: Entry[];
  pending?: Entry[];
  local_only?: Entry[];
  printings_art_mismatch?: Entry[];
  printings_unmatched?: Entry[];
  failed?: { file: string; error: string }[];
}
type Counted = "ambiguous" | "pending" | "replace" | "local_only" | "missing";

interface Entry {
  image_id?: number;
  name?: string | null;
  files?: string[];
  reason?: string | null;
  set_code?: string;
  rarity?: string;
  printings?: { set_code?: string; rarity?: string }[];
  konami_rarities?: string[];
}

const SOURCES: Record<string, string> = { ygoprodeck: "YGOPRODeck", ygoresources: "YGOResources", yugipedia: "Yugipedia" };

const line = (name: string, images = 0, printings = 0) => ({ name, images, printings });

/** Where the pictures come from, and what has none; without the lines that are 0. */
export function sourceLines({ images, printings }: PictureReport): { name: string; images: number; printings: number }[] {
  return [
    ...Object.entries(images.by_source).map(([source, count]) => line(SOURCES[source] ?? source, count, printings.by_source[source])),
    line("More than one possible", images.ambiguous, printings.ambiguous),
    line("Not looked up yet", images.pending, printings.pending),
    line("Konami lists another artwork", 0, printings.art_mismatch),
    line("Artwork cannot be checked", 0, printings.unverified),
    line("Not in Konami's list", 0, printings.unmatched),
    line("Older file, to be replaced", images.replace),
    line("Only here", images.local_only, printings.local_only),
    line("Not found", images.missing, printings.missing),
    ...Object.entries(printings.missing_reasons ?? {}).map(([reason, count]) => line(`Not found: ${reason}`, 0, count)),
  ].filter((one) => one.images > 0 || one.printings > 0);
}

const SHOWN = 50;
/** The report does not name more than these. */
const LONGEST = 500;

const lines = (entries: readonly Entry[] = [], why = (entry: Entry) => entry.reason ?? "") =>
  entries.map((entry, at) => {
    const { set_code, rarity } = entry.printings?.[0] ?? entry;
    return { key: `${at}`, name: entry.name ?? entry.files?.join(", ") ?? `${entry.image_id}`, detail: [set_code, rarity, why(entry)].filter(Boolean).join(" · ") };
  });

/** What somebody may want to look at, in lists. */
export function missingPictures(report: PictureReport): { title: string; total: string; lines: { key: string; name: string; detail: string }[] }[] {
  return [
    { title: "Not found", all: lines(report.missing) },
    { title: "More than one possible", all: lines(report.ambiguous) },
    { title: "Not looked up yet", all: lines(report.pending) },
    { title: "Konami lists another artwork", all: lines(report.printings_art_mismatch) },
    { title: "Not in Konami's list", all: lines(report.printings_unmatched, ({ konami_rarities: known }) => (known?.length ? `Konami has ${known.join(", ")}` : "")) },
    { title: "Only here", all: lines(report.local_only) },
    { title: "Failed", all: (report.failed ?? []).map(({ file, error }, at) => ({ key: `${at}`, name: file, detail: error })) },
  ].filter(({ all }) => all.length > 0).map(({ title, all }) => ({ title, total: all.length < LONGEST ? `${all.length}` : `${LONGEST} or more`, lines: all.slice(0, SHOWN) }));
}
