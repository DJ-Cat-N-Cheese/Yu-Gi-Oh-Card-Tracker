import { useEffect, useState } from "react";
import { useAddress } from "./useAddress";
import { whenDrawn } from "./whenDrawn";

/** What shows that somebody has begun to use the page. */
const USES = ["pointerdown", "keydown", "wheel", "click"] as const;
/** So long after the page opens does news still choose the tab: what a fresh load brings. */
const FOLLOW_MS = 2000;
/**
 * So long does a part that has switched by itself take no press, counted from when it is drawn: a press means what was
 * seen. As for new scan lines.
 */
const ARRIVED_MS = 400;

/**
 * The open tab, for `Tabs`. It stands in the address (`tab=`), so reload, back and a shared link show the same one.
 * `first` counts until somebody chooses, and stays what it was when the page opened.
 * `follows`: `first` is told by data that can be old when the page opens; it counts as it changes for a moment, and only
 * until somebody presses, types or scrolls, so nobody is moved away from what they are doing.
 * `follow` chooses the tab that belongs to something the page changes itself, however late, as long as nobody has pressed,
 * typed or scrolled. `arrived`: the tab has just switched by itself.
 */
export function useAddressTab<Value extends string>(values: readonly Value[], first: Value, follows = false) {
  const [params, setParams] = useAddress();
  const [start, setStart] = useState(first);
  const [used, setUsed] = useState(false);
  const [late, setLate] = useState(false);
  const [switches, setSwitches] = useState(0);
  const [settled, setSettled] = useState(0);
  const wanted = params.get("tab");
  const untouched = follows && !used;
  const open = untouched && !late;
  if (open && start !== first) {
    setStart(first);
    if (wanted === null) setSwitches(switches + 1);
  }
  useEffect(() => {
    if (!follows) return;
    const timer = setTimeout(() => setLate(true), FOLLOW_MS);
    return () => clearTimeout(timer);
  }, [follows]);
  useEffect(() => {
    if (!untouched) return;
    const use = () => setUsed(true);
    for (const type of USES) addEventListener(type, use, { capture: true, passive: true });
    return () => {
      for (const type of USES) removeEventListener(type, use, { capture: true });
    };
  }, [untouched]);
  useEffect(() => {
    if (switches === 0) return;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const callOff = whenDrawn(() => (timer = setTimeout(() => setSettled(switches), ARRIVED_MS)));
    return () => {
      callOff();
      clearTimeout(timer);
    };
  }, [switches]);
  // The tabs ignore a press on the selected tab, so the selection must follow each press immediately.
  const choose = (next: Value) =>
    setParams((before) => {
      const address = new URLSearchParams(before);
      address.set("tab", next);
      return address;
    }, { replace: true, preventScrollReset: true, flushSync: true });
  const tab = values.find((value) => value === wanted) ?? start;
  const follow = (next: Value) => {
    if (!untouched || wanted !== null || next === tab) return;
    setSwitches((before) => before + 1);
    choose(next);
  };
  return [tab, choose, follow, switches !== settled] as const;
}
