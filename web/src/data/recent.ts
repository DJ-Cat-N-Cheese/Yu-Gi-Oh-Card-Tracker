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
  } catch {}
}
