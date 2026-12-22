/**
 * Which data this page shows. The server names it in every answer, and refuses requests about data that a restored
 * backup has replaced. Then nothing on this page is true any more, and it is loaded anew.
 */
export const DATA_HEADER = "X-OpenYuGi-Data";

let known: string | undefined;
let whenReplaced = (): void => {};

export const dataHeader = (): Record<string, string> => (known === undefined ? {} : { [DATA_HEADER]: known });

export function onDataReplaced(listener: () => void): void {
  whenReplaced = listener;
}

/** False: the answer is about other data than this page, so nobody may use it. */
export function isSameData(name: string | null): boolean {
  if (name === null) return true;
  known ??= name;
  if (name === known) return true;
  whenReplaced();
  return false;
}
