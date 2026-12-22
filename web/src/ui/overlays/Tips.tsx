import { Tooltip } from "@base-ui/react/tooltip";
import { useEffect, useState } from "react";

const WAIT_MS = 400;

/** One tooltip for every element with `data-tip`: after 400 ms under the mouse, at once for the keyboard. */
export function Tips() {
  const [at, setAt] = useState<{ element: HTMLElement; text: string } | null>(null);

  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    const targetOf = (event: Event) => (event.target instanceof Element ? event.target.closest<HTMLElement>("[data-tip]") : null);
    const show = (element: HTMLElement) => element.isConnected && setAt({ element, text: element.dataset.tip ?? "" });
    const hide = () => {
      clearTimeout(timer);
      setAt(null);
    };
    const over = (event: PointerEvent) => {
      const element = targetOf(event);
      if (event.pointerType !== "mouse" || (element && event.relatedTarget instanceof Node && element.contains(event.relatedTarget))) return;
      hide();
      if (element) timer = setTimeout(() => show(element), WAIT_MS);
    };
    const focus = (event: FocusEvent) => {
      const element = targetOf(event);
      if (element?.matches(":focus-visible")) show(element);
    };
    const key = (event: KeyboardEvent) => event.key === "Escape" && hide();
    document.addEventListener("pointerover", over);
    document.addEventListener("pointerdown", hide);
    document.addEventListener("focusin", focus);
    document.addEventListener("focusout", hide);
    document.addEventListener("keydown", key);
    return () => {
      hide();
      document.removeEventListener("pointerover", over);
      document.removeEventListener("pointerdown", hide);
      document.removeEventListener("focusin", focus);
      document.removeEventListener("focusout", hide);
      document.removeEventListener("keydown", key);
    };
  }, []);

  return (
    <Tooltip.Root open={at !== null}>
      <Tooltip.Portal>
        <Tooltip.Positioner anchor={at?.element ?? null} sideOffset={6} collisionPadding={8} className="popup-place tip-place">
          {/* The element has its own accessible name, so the tooltip is only for the eyes. */}
          <Tooltip.Popup className="tip" aria-hidden="true">
            {at?.text}
          </Tooltip.Popup>
        </Tooltip.Positioner>
      </Tooltip.Portal>
    </Tooltip.Root>
  );
}
