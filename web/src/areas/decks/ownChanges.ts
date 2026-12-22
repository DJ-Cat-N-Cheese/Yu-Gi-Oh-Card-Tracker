/** The changes of cards made in this browser, also in earlier visits. Undo takes only these back without asking. */
const KEPT_AT = "openyugi-own-deck-changes";
const KEPT = 400;

let known: string[] | undefined;

function read(): string[] {
  try {
    const ids: unknown = JSON.parse(localStorage.getItem(KEPT_AT) ?? "[]");
    return Array.isArray(ids) ? ids.map(String) : [];
  } catch {
    return known ?? []; // the browser keeps nothing: at least for this visit
  }
}

export function rememberOwn(id: string): void {
  known = [...read().filter((one) => one !== id), id].slice(-KEPT);
  try {
    localStorage.setItem(KEPT_AT, JSON.stringify(known));
  } catch {} // see `read`
}

/** Read each time, as another tab may have added one. */
export const isOwn = (id: string): boolean => read().includes(id) || (known?.includes(id) ?? false);
