import { useEffect, useState } from "react";
import { useAddress } from "./useAddress";

/** What shows that somebody has begun to use the page. */
const USES = ["pointerdown", "keydown", "wheel", "click"] as const;

/**
 * The open tab, for `Tabs`. It stands in the address (`tab=`), so reload, back and a shared link show the same one.
 * `first` counts until somebody chooses, and stays what it was when the page opened.
 * `follows`: `first` is told by data that can be old when the page opens; it counts as it changes until somebody
 * presses, types or scrolls, so nobody is moved away from what they are doing.
 */
export function useAddressTab<Value extends string>(values: readonly Value[], first: Value, follows = false): [Value, (next: Value) => void] {
  const [params, setParams] = useAddress();
  const [start, setStart] = useState(first);
  const [used, setUsed] = useState(false);
  const wanted = params.get("tab");
  const open = follows && !used;
  if (open && start !== first) setStart(first);
  useEffect(() => {
    if (!open) return;
    const use = () => setUsed(true);
    for (const type of USES) addEventListener(type, use, { capture: true, passive: true });
    return () => {
      for (const type of USES) removeEventListener(type, use, { capture: true });
    };
  }, [open]);
  // The tabs ignore a press on the selected tab, so the selection must follow each press immediately.
  const choose = (next: Value) =>
    setParams((before) => {
      const address = new URLSearchParams(before);
      address.set("tab", next);
      return address;
    }, { replace: true, preventScrollReset: true, flushSync: true });
  return [values.find((value) => value === wanted) ?? start, choose];
}
