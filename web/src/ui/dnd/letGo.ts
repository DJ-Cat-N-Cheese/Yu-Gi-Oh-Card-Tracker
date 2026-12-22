import { useCallback, useEffect, useRef } from "react";

/** The place under a point. It has `data-place`, or something around it has. */
function placeAt(x: number, y: number): HTMLElement | undefined {
  for (const element of document.elementsFromPoint(x, y)) {
    const place = element.closest<HTMLElement>("[data-place]");
    if (place) return place;
  }
  return undefined;
}

/**
 * For a `DndContext`: `begin` in `onDragStart`, `end` once it is over; it says whether `put` is still to be done. `put` gets the place
 * where the mouse or the finger lets go. dnd-kit only knows the place it has drawn last. On a slow device the pointer
 * is further by then, and the card would land where it was before, or nowhere. With the keyboard `put` is not called:
 * there what is drawn is what counts.
 */
export function useLetGo(put: (item: string, place: HTMLElement | undefined) => void) {
  const latest = useRef(put); // the page may have been turned since the start
  const stop = useRef<() => void>(undefined);
  useEffect(() => {
    latest.current = put;
  });
  const end = useCallback((): boolean => {
    const held = stop.current !== undefined;
    stop.current?.();
    stop.current = undefined;
    return held;
  }, []);
  useEffect(() => () => void end(), [end]); // the page was left
  const forget = useCallback((event: KeyboardEvent) => void (event.key === "Escape" && end()), [end]); // before the first drawing dnd-kit does not say so
  const begin = (item: string, start: Event | null) => {
    const touched = start && "touches" in start ? start.target : null;
    // A finger's events go to what it touched first, and nowhere else once that has left the page.
    const [target, name] = touched ? [touched, "touchend"] : [window, "mouseup"];
    const letGo = (event: Event) => {
      end();
      const { clientX, clientY } = "changedTouches" in event ? (event as TouchEvent).changedTouches[0]! : (event as MouseEvent);
      latest.current(item, placeAt(clientX, clientY));
    };
    window.addEventListener("keydown", forget, true);
    if (touched || start instanceof MouseEvent) target.addEventListener(name!, letGo, true);
    stop.current = () => {
      window.removeEventListener("keydown", forget, true);
      target.removeEventListener(name!, letGo, true);
    };
  };
  return { begin, end };
}
