import { useEffect, useState } from "react";

const PATIENCE_MS = 4000;

/**
 * For a page with buttons that change data: it shows them only once all that stands above them is known. If a part came
 * later, it would push them down under the finger, and the press would hit the line above. True from the moment on when
 * nothing is `waiting` any more, and it stays true: what is loaded again later takes nothing away. What failed does not wait,
 * and an answer that does not come holds the rest back for a few seconds only.
 */
export function useArrived(...waiting: boolean[]): boolean {
  const [arrived, setArrived] = useState(false);
  const now = waiting.every((one) => !one);
  if (now && !arrived) setArrived(true);
  const waits = !now && !arrived;
  useEffect(() => {
    if (!waits) return;
    const timer = setTimeout(() => setArrived(true), PATIENCE_MS);
    return () => clearTimeout(timer);
  }, [waits]);
  return now || arrived;
}
