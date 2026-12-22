import { useState } from "react";

/**
 * For a page with buttons that change data: it shows them only once all that stands above them is known. If a part came
 * later, it would push them down under the finger, and the press would hit the line above. True from the moment on when
 * nothing is `waiting` any more, and it stays true: what is loaded again later takes nothing away. What failed does not wait.
 */
export function useArrived(...waiting: boolean[]): boolean {
  const [arrived, setArrived] = useState(false);
  const now = waiting.every((one) => !one);
  if (now && !arrived) setArrived(true);
  return now || arrived;
}
