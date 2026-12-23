import { useEffect } from "react";

/** Tells the window around a form that the form is saving, for the button there. It ends with the form: closed while it saves, the next one starts free. */
export function useTellBusy(busy: boolean, tell: (busy: boolean) => void): void {
  useEffect(() => {
    tell(busy);
    return () => tell(false);
  }, [busy, tell]);
}
