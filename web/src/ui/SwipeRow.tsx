import "./SwipeRow.css";

import { type MouseEvent, type PointerEvent, type ReactNode, useRef } from "react";

const STARTS_PX = 8;
const SHOWN_PX = 24;
const LEAST_PX = 96;
const PART = 0.4;
/** A finger that rests this long lifts the card instead, where cards can be dragged. */
const REST_MS = 250;

interface SwipeRowProps {
  /** What a swipe to the left does, e.g. "Remove from deck". It happens at once, so an Undo has to follow. */
  action: string;
  onSwipe: () => void;
  disabled?: boolean;
  children: ReactNode;
}

/** The inside of a row that a finger can swipe to the left. Never the only way: the row needs a button for the same. */
export function SwipeRow({ action, onSwipe, disabled = false, children }: SwipeRowProps) {
  const frame = useRef<HTMLDivElement>(null);
  const content = useRef<HTMLDivElement>(null);
  const finger = useRef<{ id: number; x: number; y: number; at: number; swiping: boolean }>(undefined);
  const swiped = useRef(false);

  const show = (moved: number) => {
    const width = content.current!.offsetWidth;
    content.current!.style.transform = moved < 0 ? `translateX(${moved}px)` : "";
    frame.current!.dataset["swipe"] = -moved >= Math.max(LEAST_PX, width * PART) ? "ready" : -moved >= SHOWN_PX ? "shown" : "on";
  };
  const end = () => {
    finger.current = undefined;
    delete frame.current!.dataset["swipe"];
    content.current!.style.transform = "";
  };
  return (
    <div className="swipe" ref={frame}>
      <span className="swipe-action" aria-hidden="true">{action}</span>
      <div
        ref={content}
        className="swipe-content"
        onPointerDown={(event: PointerEvent) => {
          swiped.current = false;
          if (disabled || event.pointerType !== "touch" || !event.isPrimary) return;
          finger.current = { id: event.pointerId, x: event.clientX, y: event.clientY, at: event.timeStamp, swiping: false };
        }}
        onPointerMove={(event: PointerEvent) => {
          const start = finger.current;
          if (!start || start.id !== event.pointerId) return;
          const across = event.clientX - start.x;
          if (!start.swiping) {
            if (Math.hypot(across, event.clientY - start.y) < STARTS_PX) return;
            if (across > 0 || Math.abs(event.clientY - start.y) > -across || event.timeStamp - start.at >= REST_MS) {
              finger.current = undefined;
              return;
            }
            start.swiping = true;
            content.current!.setPointerCapture(event.pointerId);
          }
          show(Math.min(0, across));
        }}
        onPointerUp={(event: PointerEvent) => {
          const start = finger.current;
          if (!start?.swiping || start.id !== event.pointerId) {
            finger.current = undefined;
            return;
          }
          const done = frame.current!.dataset["swipe"] === "ready";
          swiped.current = true;
          end();
          if (done) onSwipe();
        }}
        onPointerCancel={end}
        onClickCapture={(event: MouseEvent) => {
          if (!swiped.current) return;
          swiped.current = false;
          event.preventDefault();
          event.stopPropagation();
        }}
      >
        {children}
      </div>
    </div>
  );
}
