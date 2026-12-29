import "./Stepper.css";

import { type ReactNode, useEffect, useEffectEvent, useId, useLayoutEffect, useRef, useState } from "react";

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

/**
 * A quantity: one more, one less, or typed. A wrong number stops the saving buttons of its window. On a page it stops
 * only those that submit or carry `data-saves`, so every button or tap there that saves the number needs one of the two.
 */
export function Stepper({ label, value, min = 0, max = 9999, isChange = false, disabled = false, refused = 0, onChange }: StepperProps) {
  const [typed, setTyped] = useState<string>();
  const [isSaid, setSaid] = useState(false);
  // A difference goes one way: whoever types 3 over −1 means three less, and the other sign is a slip.
  const isLess = isChange && max <= 0;
  const [least, most] = isLess ? [-max, -min] : [min, max];
  /** What the typed text stands for; undefined if it is no whole number that fits here. Nothing is made of it in silence. */
  const meant = (text: string): number | undefined => {
    const [, sign, digits] = /^([+−-]?)(\d+)$/.exec(text.trim()) ?? [];
    if (!digits || (sign && (!isChange || (sign !== "+") !== isLess))) return undefined;
    const next = isLess ? -Number(digits) : Number(digits);
    return next >= min && next <= max ? next : undefined;
  };
  const isWrong = typed !== undefined && meant(typed) === undefined;
  const commit = () => {
    if (typed === undefined) return;
    const next = meant(typed);
    if (next === undefined) return setSaid(true); // what was typed stays, to be put right
    setTyped(undefined);
    if (next !== value) onChange(next);
  };
  // What did not fit can come to fit when another number changes: then it counts, or the field would show one number and another be saved.
  const retake = useEffectEvent((_limits: string) => {
    if (typed !== undefined && meant(typed) !== undefined) commit();
  });
  useEffect(() => {
    const soon = setTimeout(retake, 0, `${min} ${max}`);
    return () => clearTimeout(soon);
  }, [min, max]);
  const set = (next: number) => {
    setTyped(undefined);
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
  const wrongId = useId();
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
  // Whoever presses "save" over a wrong number would get another one saved: the press goes back to the number instead.
  const stop = useEffectEvent((event: Event) => {
    const own = root.current;
    const button = event.target instanceof Element ? event.target.closest("button") : null;
    if (!isWrong || !button || !own || own.contains(button)) return;
    // A number belongs to the window or the part of the page it is in; a button of a page that saves it from elsewhere,
    // such as a bar on a phone, is marked. A window over a page saves what is in the window.
    const around = own.closest("dialog, [role=dialog]");
    const isNear = around ? around.contains(button) : !button.closest("dialog, [role=dialog]") && (button.matches("[data-saves]") || !!own.closest("form, section, main")?.contains(button));
    if (!isNear) return;
    // The number keeps the focus, or its message would come now and move the button away from under the pointer.
    if (event.type === "mousedown") return event.preventDefault();
    // In a window the main button saves. On a page it often only opens one, so there the saving ones are marked.
    if (!button.matches(around ? '[type="submit"], .btn--main, .btn--danger, .btn--confirm, [data-saves]' : '[type="submit"], [data-saves]')) return;
    event.preventDefault();
    event.stopPropagation();
    setSaid(true);
    own.querySelector("input")?.focus();
    // Once the message is there. A field that still has the focus, or WebKit, does not scroll by itself.
    requestAnimationFrame(() => own.scrollIntoView({ block: "center" }));
  });
  useEffect(() => {
    const onPress = (event: Event) => stop(event);
    for (const type of ["mousedown", "click"]) window.addEventListener(type, onPress, true); // before React hears of it
    return () => {
      for (const type of ["mousedown", "click"]) window.removeEventListener(type, onPress, true);
    };
  }, []);
  return (
    <span ref={root} className="stepper" role="group" aria-label={label}>
      <IconButton icon="minus" label="One less" disabled={disabled || value <= min} onClick={() => set(value - 1)} />
      <span ref={box} className="stepper-box"><input
        className="stepper-input"
        inputMode="numeric"
        autoComplete="off"
        aria-label={label}
        aria-invalid={(isSaid && isWrong) || undefined}
        aria-describedby={isSaid && isWrong ? wrongId : undefined}
        disabled={disabled}
        value={typed ?? (isChange ? signed(value) : value)}
        onFocus={(event) => event.target.select()}
        onChange={(event) => {
          setTyped(event.target.value);
          if (meant(event.target.value) !== undefined) setSaid(false);
        }}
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
      {isSaid && isWrong && <span className="stepper-wrong" id={wrongId} role="alert"><Icon name="warning" />Enter a whole number from {least.toLocaleString("en-US")} to {most.toLocaleString("en-US")}</span>}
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
