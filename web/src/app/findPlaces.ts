import { AREAS, type Place, PLACES_UNDER_MORE } from "./nav";

/** What people also call a page: what it is for, and its names and addresses in the older app. */
export const ALSO: Record<string, string> = {
  "/": "dashboard overview metrics value start",
  "/cards": "collection browse filter manage owned cards binder prices variants",
  "/storage": "binders boxes slots places locations",
  "/sealed": "products boosters packs displays tins openings unopened",
  "/sets": "browse sets completion progress missing expansions",
  "/scan": "scan cards camera recognition photo phone",
  "/scan/lab": "scanner debug lab benchmark recording log developer",
  "/review": "questions unclear unknown scans pending",
  "/add": "add by hand remove take out delete cards bulk add bulk_add quick add rapidly",
  "/import": "import tools csv ydk xlsx excel json backup cardmarket restore file",
  "/collections/merge": "combine join collections",
  "/decks": "deck builder pull list pull-lists test hand ydk ban list banlist archetype",
  "/playtest": "playtest board tabletop sandbox duel hand master rule",
  "/money": "profit loss ledger sales spend cost basis value",
  "/money/purchases": "purchases orders spend totals cost basis invoices shipping",
  "/money/sellers": "shops vendors dealers from whom delivery days transit",
  "/history": "audit log changes undo who when before after changelog",
  "/updates": "refresh download pictures images prices card database sync cardmarket yugipedia",
  "/catalog": "edit card db db_editor local card database variants inspect",
  "/updates?part=rates": "currency currencies dollar euro ecb conversion",
  "/settings?tab=backup": "restore download zip save copy",
  "/settings": "configuration preferences language api keys password appearance dark light sample",
};

const PLACES: Place[] = [
  ...new Map([...AREAS.flatMap((area) => [area, ...area.pages]), ...PLACES_UNDER_MORE].map((place) => [place.to, place])).values(),
  { label: "Scan lab", to: "/scan/lab", icon: "camera" },
  // Parts of a page that somebody looks for by name.
  { label: "Settings, Backup", to: "/settings?tab=backup", icon: "system" },
  { label: "Updates, Exchange rates", to: "/updates?part=rates", icon: "refresh" },
];

/** Pages whose name has the text come first, then those that are also called so, have it in the address, or are about it. */
export function findPlaces(text: string): Place[] {
  const wanted = text.trim().toLowerCase();
  if (!wanted) return [];
  const named = PLACES.filter(({ label }) => label.toLowerCase().includes(wanted));
  const about = PLACES.filter(({ to }) => ` ${ALSO[to] ?? ""}`.includes(` ${wanted}`) || (wanted.length > 2 && to.includes(wanted)));
  return [...new Set([...named, ...about])];
}
