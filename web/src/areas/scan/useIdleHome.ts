import { useEffect } from "react";
import { useNavigate } from "react-router";

const HOUR = 60 * 60 * 1000;
const INPUT = ["pointermove", "pointerdown", "keydown", "wheel", "touchstart"];

/** After an hour without input the page and its camera close, and Home says why. Not while cards are laid under the camera: that is no input. */
export function useIdleHome(scanning: boolean): void {
  const go = useNavigate();
  useEffect(() => {
    if (scanning) return;
    let last = Date.now();
    const heard = () => { last = Date.now(); };
    INPUT.forEach((name) => document.addEventListener(name, heard, { passive: true }));
    const timer = setInterval(() => {
      if (Date.now() - last >= HOUR) void go("/?scan=closed", { replace: true });
    }, 60_000);
    return () => {
      clearInterval(timer);
      INPUT.forEach((name) => document.removeEventListener(name, heard));
    };
  }, [go, scanning]);
}
