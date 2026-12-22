import "./LargePicture.css";

import { type PointerEvent, type ReactNode, useEffect, useEffectEvent, useRef, useState } from "react";

import { largePicture } from "../data/addresses";

const WAIT_MS = 600; // after the words, so moving over a list stays calm
const WIDTH = 340;
const GAP = 14;

/**
 * Around tiles or rows with small card pictures: the mouse resting on one shows it large beside it. An extra for the
 * mouse only, so a screen reader is told nothing; everybody else opens the card.
 */
export function LargePicture({ children }: { children: ReactNode }) {
  const [shown, setShown] = useState<{ small: string; left: number; top: number }>();
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);
  const next = useRef<() => void>(undefined); // what the timer will do
  const hide = () => {
    clearTimeout(timer.current);
    next.current = undefined;
    setShown(undefined);
  };
  const over = ({ pointerType, buttons, target }: PointerEvent) => {
    hide();
    if (pointerType !== "mouse" || buttons > 0 || !(target instanceof Element)) return;
    const item = target.closest("li, .tile");
    const picture = item?.querySelector<HTMLImageElement>("img.thumb, .art img");
    if (!picture) return;
    next.current = () => {
      next.current = undefined;
      if (!item?.matches(":hover")) return; // it was scrolled away
      const { left, right, top, bottom } = picture.getBoundingClientRect();
      const height = (WIDTH * 86) / 59;
      const beside = right + GAP + WIDTH <= window.innerWidth ? right + GAP : left - GAP - WIDTH;
      if (!picture.isConnected || beside < 0) return; // no room: the picture is large already
      setShown({ small: picture.currentSrc || picture.src, left: beside, top: Math.max(GAP, Math.min((top + bottom - height) / 2, window.innerHeight - height - GAP)) });
    };
    timer.current = setTimeout(next.current, WAIT_MS);
  };
  const leave = useEffectEvent(hide);
  /** The page may still move while it loads: the wait begins again, and what is open goes. */
  const scrolled = useEffectEvent(() => {
    const waiting = next.current;
    hide();
    if (!waiting) return;
    next.current = waiting;
    timer.current = setTimeout(waiting, WAIT_MS);
  });
  useEffect(() => {
    const onScroll = () => scrolled();
    const away = () => leave();
    document.addEventListener("scroll", onScroll, true);
    document.addEventListener("keydown", away, true);
    return () => {
      document.removeEventListener("scroll", onScroll, true);
      document.removeEventListener("keydown", away, true);
      clearTimeout(timer.current);
    };
  }, []);
  return (
    <div onPointerOver={over} onPointerLeave={hide} onPointerDown={hide}>
      {children}
      {shown && (
        <img
          className="large-picture"
          alt=""
          src={largePicture(new URL(shown.small).pathname + new URL(shown.small).search)}
          style={{ left: shown.left, top: shown.top, width: WIDTH, backgroundImage: `url("${shown.small}")` }}
        />
      )}
    </div>
  );
}
