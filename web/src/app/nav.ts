import type { IconName } from "../ui/icons";

/** Every place in the menus. The side menu, the tabs, the bottom bar and More all come from here. */
export interface Place {
  label: string;
  to: string;
  icon: IconName;
}

export interface Area extends Place {
  /** Sub-pages; the first one is the area's own address. */
  pages: Place[];
}

export const AREAS: Area[] = [
  { label: "Home", to: "/", icon: "home", pages: [] },
  {
    label: "Cards",
    to: "/cards",
    icon: "cards",
    pages: [
      { label: "Collection", to: "/cards", icon: "cards" },
      { label: "Storage", to: "/storage", icon: "storage" },
      { label: "Sealed", to: "/sealed", icon: "sealed" },
      { label: "Sets", to: "/sets", icon: "sets" },
    ],
  },
  {
    label: "Add",
    to: "/scan",
    icon: "plus",
    pages: [
      { label: "Scan", to: "/scan", icon: "camera" },
      { label: "Review", to: "/review", icon: "check" },
      { label: "Add or remove", to: "/add", icon: "plus" },
      { label: "Import", to: "/import", icon: "file" },
      { label: "Merge", to: "/collections/merge", icon: "copies" },
    ],
  },
  {
    label: "Decks",
    to: "/decks",
    icon: "decks",
    pages: [
      { label: "All decks", to: "/decks", icon: "decks" },
      { label: "Playtest", to: "/playtest", icon: "play" },
    ],
  },
  {
    label: "Money",
    to: "/money",
    icon: "money",
    pages: [
      { label: "Profit and loss", to: "/money", icon: "money" },
      { label: "Purchases", to: "/money/purchases", icon: "tag" },
      { label: "Sellers", to: "/money/sellers", icon: "list" },
    ],
  },
  { label: "History", to: "/history", icon: "history", pages: [] },
  {
    label: "System",
    to: "/updates",
    icon: "system",
    pages: [
      { label: "Updates", to: "/updates", icon: "refresh" },
      { label: "Card catalog", to: "/catalog", icon: "edit" },
      { label: "Settings", to: "/settings", icon: "system" },
    ],
  },
];

export const DOCUMENTATION_URL = "https://github.com/DJ-Cat-N-Cheese/Yu-Gi-Oh-Card-Tracker/tree/main/docs";
export const MORE = "/more";
const IN_THE_BOTTOM_BAR = new Set(["/", "/cards", "/scan", "/decks"]);

/** What the phone shows under More: every place that is not in its bottom bar. */
export const PLACES_UNDER_MORE: Place[] = AREAS.flatMap((area): Place[] => (area.pages.length > 0 ? area.pages : [area])).filter(
  (place) => !IN_THE_BOTTOM_BAR.has(place.to),
);

export function isAt(place: Place, path: string): boolean {
  return path === place.to || (place.to !== "/" && path.startsWith(`${place.to}/`));
}

export interface Here {
  area: Area | undefined;
  page: Place | undefined;
}

/** Where an address belongs in the menu. The longest matching address wins: /money/purchases is not /money. */
export function whereIs(path: string): Here {
  let here: Here = { area: undefined, page: undefined };
  let length = 0;
  for (const area of AREAS) {
    for (const page of area.pages.length > 0 ? area.pages : [area]) {
      if (isAt(page, path) && page.to.length > length) {
        here = { area, page };
        length = page.to.length;
      }
    }
  }
  return here;
}

/** Addresses that `oldAddresses.ts` has to look at; the others need not wait for it. */
export const PERHAPS_OLD = /^\/(\/|(collection|bulk_add|db_editor|login|purchases)\b|(storage|decks)\/*\?)/;
