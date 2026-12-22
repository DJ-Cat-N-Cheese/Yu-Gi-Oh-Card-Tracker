import "./LargePicture.css";

import { type PointerEvent, type ReactNode, useEffect, useEffectEvent, useRef, useState } from "react";

const WAIT_MS = 600; // after the words, so moving over a list stays calm
const WIDTH = 340;
const GAP = 14;

/** The same picture in the size for looking at. */
const largeOf = (address: string): string =>
  address.startsWith("/media/cards/") ? `${address.split("?")[0]}?size=large` : address.replace("size=small", "size=full");

/**
 * Around tiles or rows with small card pictures: the mouse resting on one shows it large beside it. An extra for the
 * mouse only, so a screen reader is told nothing; everybody else opens the card.
 */
export function LargePicture({ children }: { children: ReactNode }) {
  const [shown, setShown] = useState<{ small: string; left: number; top: number }>();
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);
  const hide = () => {
    clearTimeout(timer.current);
    setShown(undefined);
  };
  const over = ({ pointerType, buttons, target }: PointerEvent) => {
    hide();
    if (pointerType !== "mouse" || buttons > 0 || !(target instanceof Element)) return;
    const picture = target.closest("li, .tile")?.querySelector<HTMLImageElement>("img.thumb, .art img");
    if (!picture) return;
    timer.current = setTimeout(() => {
      const { left, right, top, bottom } = picture.getBoundingClientRect();
      const height = (WIDTH * 86) / 59;
      const beside = right + GAP + WIDTH <= window.innerWidth ? right + GAP : left - GAP - WIDTH;
      if (!picture.isConnected || beside < 0) return; // no room: the picture is large already
      setShown({ small: picture.currentSrc || picture.src, left: beside, top: Math.max(GAP, Math.min((top + bottom - height) / 2, window.innerHeight - height - GAP)) });
    }, WAIT_MS);
  };
  const leave = useEffectEvent(hide);
  useEffect(() => {
    const away = () => leave();
    document.addEventListener("scroll", away, true);
    document.addEventListener("keydown", away, true);
    return () => {
      document.removeEventListener("scroll", away, true);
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
          src={largeOf(new URL(shown.small).pathname + new URL(shown.small).search)}
          style={{ left: shown.left, top: shown.top, width: WIDTH, backgroundImage: `url("${shown.small}")` }}
        />
      )}
    </div>
  );
}
