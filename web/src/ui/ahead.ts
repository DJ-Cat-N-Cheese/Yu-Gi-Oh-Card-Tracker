/** Loads the page of an address before it is opened. The frame says how; see `app/router.tsx`. */
let load: ((to: string) => void) | undefined;
export const setAhead = (how: (to: string) => void): void => void (load = how);
export const ahead = (to: string): void => load?.(to);
