import { useEffect, useState } from "react";
import { useSearchParams } from "react-router";

const WAIT_MS = 250;

/**
 * The text of a search field that stands in the address as `?q=`, a moment after the last letter. If something is
 * pressed before that, it is written at once: a new address that comes after the click would stop the page that opens.
 */
export function useAddressText(name = "q"): [string, (typed: string) => void] {
  const [params, setParams] = useSearchParams();
  const inAddress = params.get(name) ?? "";
  const [typed, setTyped] = useState(inAddress);
  const [seen, setSeen] = useState(inAddress);
  const [written, setWritten] = useState(inAddress);
  if (seen !== inAddress) {
    setSeen(inAddress);
    if (inAddress !== written) {
      // Back, forward or a link changed it, not this field.
      setWritten(inAddress);
      setTyped(inAddress);
    }
  }
  useEffect(() => {
    const text = typed.trim() ? typed : "";
    if (text === inAddress) return;
    const stop = () => {
      clearTimeout(timer);
      document.removeEventListener("pointerdown", write, true);
      document.removeEventListener("keydown", onEnter, true);
    };
    const write = () => {
      stop();
      setWritten(text);
      setParams((before) => {
        const next = new URLSearchParams(before);
        if (text) next.set(name, text);
        else next.delete(name);
        return next;
      }, { replace: true, preventScrollReset: true });
    };
    const onEnter = (event: KeyboardEvent) => event.key === "Enter" && write();
    const timer = setTimeout(write, WAIT_MS);
    document.addEventListener("pointerdown", write, true);
    document.addEventListener("keydown", onEnter, true);
    return stop;
  }, [name, typed, inAddress, setParams]);
  return [typed, setTyped];
}
