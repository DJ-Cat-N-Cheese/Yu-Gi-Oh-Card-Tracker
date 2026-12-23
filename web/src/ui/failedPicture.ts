import { useCallback, useEffect, useRef, useState } from "react";

// Each question goes only to our own server. First soon, for what it had no time to wait for. Then after more than a minute: so long it asks
// nothing of a site that does not answer.
const WAITS_MS = [2000, 6000, 65_000, 65_000, 65_000, 65_000];

/** Which pictures could not be loaded, and how to say so. Each is asked for again a few times, and once it is there it is none of them
 * any more: it shows without a reload. */
export function useFailedPictures(): [ReadonlySet<string>, (address: string) => void] {
  const [failed, setFailed] = useState<ReadonlySet<string>>(new Set());
  const timers = useRef(new Map<string, ReturnType<typeof setTimeout>>());
  useEffect(() => {
    const running = timers.current;
    return () => {
      running.forEach(clearTimeout);
      running.clear();
    };
  }, []);
  const fail = useCallback((address: string) => {
    setFailed((before) => new Set(before).add(address));
    const running = timers.current;
    if (running.has(address)) return;
    const ask = (tries: number) => {
      const picture = new Image(); // aside, so that nothing flickers
      picture.addEventListener("load", () => {
        clearTimeout(running.get(address));
        running.delete(address);
        setFailed((before) => new Set([...before].filter((one) => one !== address)));
      });
      picture.src = address;
      if (tries < WAITS_MS.length) running.set(address, setTimeout(ask, WAITS_MS[tries], tries + 1));
    };
    running.set(address, setTimeout(ask, WAITS_MS[0], 1));
  }, []);
  return [failed, fail];
}
