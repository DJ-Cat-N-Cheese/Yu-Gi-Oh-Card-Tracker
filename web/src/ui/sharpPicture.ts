import { type RefObject, useEffect, useState } from "react";

import { largePicture } from "../data/addresses";

const FILE_WIDTH = 268; // of the normal file
const SOFT_FROM = 1.15; // so much more than the file has can be seen
const REST_MS = 600;

const sharp = new Set<string>();
const tried = new Set<string>();
const seen = new Map<Element, (isIn: boolean) => void>();
let observer: IntersectionObserver | undefined;
let queue = Promise.resolve();

function watch(element: Element, tell: (isIn: boolean) => void): () => void {
  observer ??= new IntersectionObserver((entries) => entries.forEach(({ target, isIntersecting }) => seen.get(target)?.(isIntersecting)));
  seen.set(element, tell);
  observer.observe(element);
  return () => {
    seen.delete(element);
    observer!.unobserve(element);
  };
}

/** Loads the large file, one after the other, so that the pictures of the next screen never wait for them. */
function load(address: string, isWanted: () => boolean): Promise<boolean> {
  const loaded = queue.then(async () => {
    if (tried.has(address)) return sharp.has(address);
    if (!isWanted()) return false;
    tried.add(address);
    const image = new Image();
    image.src = largePicture(address);
    await image.decode().then(() => sharp.add(address), () => undefined); // there is none, or no connection to its source
    return sharp.has(address);
  });
  queue = loaded.then(() => undefined);
  return loaded;
}

/**
 * The address to show for a card's picture. It begins with the normal file, which is there at once. Where the screen
 * shows more than that file has, and the picture stays in view, the large file takes its place once it is loaded.
 */
export function useSharpPicture(address: string | undefined, place: RefObject<HTMLImageElement | null>): string | undefined {
  const [large, setLarge] = useState(() => (address !== undefined && sharp.has(address) ? address : undefined));
  useEffect(() => {
    const image = place.current;
    if (!image || !address?.startsWith("/media/cards/") || large === address || window.devicePixelRatio <= 1) return;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let isIn = false;
    const stop = watch(image, (now) => {
      isIn = now;
      clearTimeout(timer);
      if (!now) return;
      timer = setTimeout(() => {
        if (image.clientWidth * window.devicePixelRatio < FILE_WIDTH * SOFT_FROM) return;
        void load(address, () => isIn).then((isThere) => isThere && isIn && setLarge(address));
      }, REST_MS);
    });
    return () => {
      isIn = false;
      clearTimeout(timer);
      stop();
    };
  }, [address, large, place]);
  return address !== undefined && large === address ? largePicture(address) : address;
}
