/** Walks on `bar`, to the right of `heading`. */
export function mount(bar: HTMLElement, heading: HTMLElement, options?: { done?: () => void }): {
  /** False: there is no room. */
  visit: () => boolean;
  stop: () => void;
  destroy: () => void;
};
/** Once across the window. `bottom`: what it runs on, above the edge; `over`: something in the way, `h` high at `x`. */
export function run(options?: { bottom?: number; over?: { x: number; h: number } }): { stop: () => void } | false;
/** Five quick taps on `element` call `start`, unless `free` says no. */
export function hide(element: Element, start: () => void, free?: () => boolean): () => void;
