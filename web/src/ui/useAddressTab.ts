import { useState } from "react";
import { useAddress } from "./useAddress";

/**
 * The open tab, for `Tabs`. It stands in the address (`tab=`), so reload, back and a shared link show the same one.
 * `first` counts until somebody chooses, and stays what it was when the page opened.
 */
export function useAddressTab<Value extends string>(values: readonly Value[], first: Value): [Value, (next: Value) => void] {
  const [params, setParams] = useAddress();
  const [start] = useState(first);
  const wanted = params.get("tab");
  // The tabs ignore a press on the selected tab, so the selection must follow each press immediately.
  const choose = (next: Value) =>
    setParams((before) => {
      const address = new URLSearchParams(before);
      address.set("tab", next);
      return address;
    }, { replace: true, preventScrollReset: true, flushSync: true });
  return [values.find((value) => value === wanted) ?? start, choose];
}
