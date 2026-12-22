import { useEffect, useEffectEvent } from "react";

/** What is open over the page, the newest last. */
const open: (() => void)[] = [];

/**
 * The back button of the browser or phone closes what is open over the page, and the page stays. `Dialog` and the
 * menus do this already. The first page of a visit is the exception: going back from there leaves the app, and the
 * browser asks nobody.
 */
export function useClosesOnBack(isOpen: boolean, onClose: () => void): void {
  const close = useEffectEvent(onClose);
  useEffect(() => {
    if (!isOpen) return;
    const entry = () => close();
    open.push(entry);
    return () => void open.splice(open.indexOf(entry), 1);
  }, [isOpen]);
}

/** For the frame, which stops the router. */
export const isSomethingOpen = (): boolean => open.length > 0;
export const closeNewest = (): void => open.at(-1)?.();
