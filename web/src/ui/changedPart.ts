type Parts = readonly [same: string, changed: string, same: string];

/** Where two texts differ: what they share in front and at the end, and the part between. */
export function changedPart(from: string, to: string): { from: Parts; to: Parts } {
  const [a, b] = [[...from], [...to]];
  const most = Math.min(a.length, b.length);
  let start = 0;
  while (start < most && a[start] === b[start]) start++;
  let end = 0;
  while (end < most - start && a[a.length - 1 - end] === b[b.length - 1 - end]) end++;
  const cut = (all: string[]): Parts => [all.slice(0, start).join(""), all.slice(start, all.length - end).join(""), all.slice(all.length - end).join("")];
  return { from: cut(a), to: cut(b) };
}

const SHOWN = 90;
const BEFORE = 24;

/** Two long texts, each only from shortly before the place where they differ. */
export function aroundChange(from: string, to: string): { from: string; to: string } {
  const at = changedPart(from, to).from[0].length;
  const start = at <= BEFORE ? 0 : from.lastIndexOf(" ", at - BEFORE) + 1;
  const cut = (text: string) => `${start > 0 ? "… " : ""}${text.slice(start, start + SHOWN).trimEnd()}${text.length > start + SHOWN ? " …" : ""}`;
  return { from: cut(from), to: cut(to) };
}
