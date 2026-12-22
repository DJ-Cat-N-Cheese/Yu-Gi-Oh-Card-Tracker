import "./Stepper.css";

import { type ReactNode, useEffect, useEffectEvent, useLayoutEffect, useRef, useState } from "react";

import { Button, IconButton } from "./Button";
import { Icon } from "./Icon";
import { lostFocus } from "./lostFocus";

interface StepperProps {
  /** What is counted, e.g. `Copies of Azure Dragon`. */
  label: string;
  value: number;
  min?: number;
  max?: number;
  /** A difference: `+2`, or with `max` 0 `−1`. */
  isChange?: boolean;
  disabled?: boolean;
  /** How often a change was refused, from `useQuantity`: the number is tinted for a moment. */
  refused?: number;
  onChange: (value: number) => void;
}

/** `+2`, `−1` */
export const signed = (value: number): string => `${value > 0 ? "+" : value < 0 ? "−" : ""}${Math.abs(value).toLocaleString("en-US")}`;

/** A quantity: one more, one less, or typed. */
export function Stepper({ label, value, min = 0, max = 9999, isChange = false, disabled = false, refused = 0, onChange }: StepperProps) {
  const [typed, setTyped] = useState<string>();
  const commit = () => {
    if (typed === undefined) return;
    setTyped(undefined);
    const [, sign, digits] = /^([+−-]?)(\d+)$/.exec(typed.trim()) ?? [];
    if (!digits || (sign && !isChange)) return;
    // A difference goes one way: whoever types 3 over −1 means three less. The other sign is a slip, and changes nothing.
    const isLess = isChange && max <= 0;
    if (sign && (sign !== "+") !== isLess) return;
    set(isLess ? -Number(digits) : Number(digits));
  };
  const set = (next: number) => {
    const valid = Math.min(max, Math.max(min, next));
    if (valid !== value) onChange(valid);
  };
  // With "back" the page goes before the field is left. A layout effect, so that `useQuantity` still hears of it.
  const leave = useEffectEvent(() => {
    if (!disabled) commit();
  });
  useLayoutEffect(() => {
    const onLeave = () => leave();
    window.addEventListener("pagehide", onLeave); // the app is closed; `useQuantity` listens after this
    return () => {
      window.removeEventListener("pagehide", onLeave);
      leave();
    };
  }, []);
  const root = useRef<HTMLSpanElement>(null);
  const box = useRef<HTMLSpanElement>(null);
  const shown = useRef(value);
  useLayoutEffect(() => {
    if (value === shown.current) return;
    moveNumber(box.current!.firstElementChild!, value > shown.current);
    shown.current = value;
  }, [value]);
  useEffect(() => {
    if (refused > 0) box.current?.animate([{ backgroundColor: "var(--badt)" }, { backgroundColor: "transparent" }], { duration: 900, easing: "ease-in" });
  }, [refused]);
  useLayoutEffect(() => {
    const { activeElement } = document;
    if (disabled && activeElement instanceof HTMLElement && root.current?.contains(activeElement)) lostFocus.leave(activeElement);
  }, [disabled]);
  return (
    <span ref={root} className="stepper" role="group" aria-label={label}>
      <IconButton icon="minus" label="One less" disabled={disabled || value <= min} onClick={() => set(value - 1)} />
      <span ref={box} className="stepper-box"><input
        className="stepper-input"
        inputMode="numeric"
        autoComplete="off"
        aria-label={label}
        disabled={disabled}
        value={typed ?? (isChange ? signed(value) : value)}
        onFocus={(event) => event.target.select()}
        onChange={(event) => setTyped(event.target.value)}
        onBlur={commit}
        onKeyDown={(event) => {
          if (event.key === "Enter") commit();
          const step = event.key === "ArrowUp" ? 1 : event.key === "ArrowDown" ? -1 : 0;
          if (step === 0) return;
          event.preventDefault();
          setTyped(undefined);
          set(value + step);
        }}
      /></span>
      <IconButton icon="plus" label="One more" disabled={disabled || value >= max} onClick={() => set(value + 1)} />
    </span>
  );
}

/** A new number comes from below if it is more, from above if it is less. The number itself is right at once. */
function moveNumber(element: Element, more: boolean): void {
  const duration = Number.parseFloat(getComputedStyle(element).getPropertyValue("--d-pop"));
  if (duration > 0) element.animate([{ transform: `translateY(${more ? 6 : -6}px)`, opacity: 0 }, { transform: "none", opacity: 1 }], { duration, easing: "cubic-bezier(.2,.8,.2,1)" });
}

/**
 * Beside a `Stepper`: shows Undo for a while in the place of something that does not matter just then, e.g. the price,
 * so nothing moves. `undo` and `onHold` come from `useQuantity`: its time stands still while the mouse or the keyboard is
 * on it or on the number.
 */
export function UndoPlace({ undo, onHold, children }: { undo: (() => void) | undefined; onHold?: (held: boolean) => void; children: ReactNode }) {
  const place = useRef<HTMLSpanElement>(null);
  const hold = useEffectEvent((held: boolean) => onHold?.(held));
  const isOpen = undo !== undefined;
  useEffect(() => {
    const around = place.current?.parentElement;
    if (!isOpen || !around) return;
    const isHeld = () => [...around.querySelectorAll(":scope > .stepper, :scope > .undo-place")].some((part) => part.matches(":hover") || part.querySelector(":focus-visible"));
    const timer = setInterval(() => hold(isHeld()), 250);
    return () => clearInterval(timer);
  }, [isOpen]);
  return (
    <span className="undo-place" ref={place}>
      <span className={undo ? "undo-hidden" : undefined}>{children}</span>
      {undo && (
        <Button
          small
          onClick={(event) => {
            // The button goes, so the keyboard goes on at the number.
            event.currentTarget.closest(".undo-place")?.parentElement?.querySelector<HTMLElement>(".stepper button:last-child")?.focus();
            undo();
          }}
        >
          <Icon name="undo" />
          Undo
        </Button>
      )}
    </span>
  );
}
