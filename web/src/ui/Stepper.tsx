import "./Stepper.css";

import { type ReactNode, useEffectEvent, useLayoutEffect, useState } from "react";

import { Button, IconButton } from "./Button";
import { Icon } from "./Icon";

interface StepperProps {
  /** What is counted, e.g. `Copies of Azure Dragon`. */
  label: string;
  value: number;
  min?: number;
  max?: number;
  disabled?: boolean;
  onChange: (value: number) => void;
}

/** A quantity: one more, one less, or typed. */
export function Stepper({ label, value, min = 0, max = 9999, disabled = false, onChange }: StepperProps) {
  const [typed, setTyped] = useState<string>();
  const commit = () => {
    if (typed === undefined) return;
    setTyped(undefined);
    if (/^\d+$/.test(typed.trim())) set(Number(typed));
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
  return (
    <span className="stepper" role="group" aria-label={label}>
      <IconButton icon="minus" label="One less" disabled={disabled || value <= min} onClick={() => set(value - 1)} />
      <input
        className="stepper-input"
        inputMode="numeric"
        autoComplete="off"
        aria-label={label}
        disabled={disabled}
        value={typed ?? value}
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
      />
      <IconButton icon="plus" label="One more" disabled={disabled || value >= max} onClick={() => set(value + 1)} />
    </span>
  );
}

/**
 * Beside a `Stepper`: shows Undo for a while in the place of something that does not matter just then, e.g. the price,
 * so nothing moves. `undo` comes from `useQuantity`.
 */
export function UndoPlace({ undo, children }: { undo: (() => void) | undefined; children: ReactNode }) {
  return (
    <span className="undo-place">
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
