import { useEffect, useState } from "react";

/** Without a click after it, a press is over this long after the finger was lifted. */
const CLICK_MS = 300;

/** Whether a mouse button or a finger is down, until the click that comes of it has been heard. */
function usePressed(): boolean {
  const [isPressed, setPressed] = useState(false);
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    const endAfter = (ms: number) => {
      clearTimeout(timer);
      timer = setTimeout(setPressed, ms, false);
    };
    const hear = ({ type }: Event) => {
      if (type === "pointerdown") {
        clearTimeout(timer);
        setPressed(true);
      } else endAfter(type === "pointerup" ? CLICK_MS : 0); // after a click, once the button has heard it
    };
    const events = ["pointerdown", "pointerup", "pointercancel", "click"] as const;
    for (const name of events) window.addEventListener(name, hear, true);
    return () => {
      clearTimeout(timer);
      for (const name of events) window.removeEventListener(name, hear, true);
    };
  }, []);
  return isPressed;
}

/**
 * What an answer of the server says, but none that comes during a press: it would move the button away before the press is
 * over, and the press would be lost. `about`: what was asked. For another question the newest counts at once.
 */
export function useAfterPress<T extends object>(latest: T, about: string): T {
  const isPressed = usePressed();
  const [shown, setShown] = useState({ latest, about });
  const isSame = shown.about === about && (Object.keys(latest) as (keyof T)[]).every((key) => Object.is(shown.latest[key], latest[key]));
  if (isSame || (isPressed && shown.about === about)) return shown.latest;
  setShown({ latest, about });
  return latest;
}
