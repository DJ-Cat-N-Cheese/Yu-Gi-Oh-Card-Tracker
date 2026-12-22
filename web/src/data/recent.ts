/** What the quick search shows before something is typed. Only in this browser, and gone when the session has ended. */

const KEY = "openyugi-recent";
/** The collection that this browser showed last, see `openCollection.ts`. */
export const SHOWN = "openyugi-collection";
const MOST = 5;

export interface Recent {
  searches: string[];
  /** Card ids. */
  cards: number[];
}

export function recent(): Recent {
  try {
    const { searches, cards } = JSON.parse(localStorage.getItem(KEY) ?? "{}") as Partial<Recent>;
    return {
      searches: Array.isArray(searches) ? searches.filter((text) => typeof text === "string") : [],
      cards: Array.isArray(cards) ? cards.filter((id) => typeof id === "number") : [],
    };
  } catch {
    return { searches: [], cards: [] }; // damaged, or the browser keeps nothing
  }
}

const FAN = "openyugi-fan";
/** The pictures at the top of Home when it was last open: they are asked for at once, not only when all cards are known.
 * None of them: the collection was empty. Null: not known. */
export function lastFan(): number[] | null {
  try {
    const images: unknown = JSON.parse(localStorage.getItem(FAN) ?? "null");
    return Array.isArray(images) ? images.filter((id) => typeof id === "number").slice(0, 3) : null;
  } catch {
    return null;
  }
}
export function rememberFan(images: readonly number[]): void {
  try {
    localStorage.setItem(FAN, JSON.stringify(images));
  } catch {}
}

function keep(next: Recent): void {
  try {
    localStorage.setItem(KEY, JSON.stringify(next));
  } catch {} // then there is no list, which nobody needs
}

const inFront = <Item>(item: Item, items: Item[]) => [item, ...items.filter((other) => other !== item)].slice(0, MOST);

export function rememberSearch(text: string): void {
  const now = recent();
  if (text.trim()) keep({ ...now, searches: inFront(text.trim(), now.searches) });
}

export function rememberCard(id: number): void {
  const now = recent();
  keep({ ...now, cards: inFront(id, now.cards) });
}

export function forgetRecent(): void {
  try {
    localStorage.removeItem(KEY);
    localStorage.removeItem(SHOWN);
    localStorage.removeItem(FAN);
  } catch {}
}
