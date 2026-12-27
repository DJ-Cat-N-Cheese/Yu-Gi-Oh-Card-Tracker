import { useEffect, useLayoutEffect, useRef } from "react";

/** Tells the window around a form that the form is saving, for the button there. It ends with the form: closed while it saves, the next one starts free. */
export function useTellBusy(busy: boolean, tell: (busy: boolean) => void): void {
  useEffect(() => {
    tell(busy);
    return () => tell(false);
  }, [busy, tell]);
}

/** A save can still finish after this form has been replaced. Show its receipt, but only close the form that sent it. */
export function useCloseAfterSave(close: () => void): () => void {
  const here = useRef(false);
  useLayoutEffect(() => {
    here.current = true;
    return () => { here.current = false; };
  }, []);
  return () => {
    if (here.current) close();
  };
}
