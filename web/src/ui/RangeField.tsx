import "./RangeField.css";

import { Slider } from "@base-ui/react/slider";
import { useState } from "react";

import { TextField } from "./Field";

export interface Range {
  /** Null: no limit on this side. */
  from: number | null;
  to: number | null;
}

interface RangeFieldProps {
  label: string;
  min: number;
  max: number;
  step?: number;
  value: Range;
  onChange: (value: Range) => void;
  format?: (value: number) => string;
}

/** From and to, by dragging or by typing. An end at its edge means no limit, so nothing is lost beyond it. */
export function RangeField({ label, min, max, step = 1, value, onChange, format = String }: RangeFieldProps) {
  const clamp = (amount: number) => Math.min(max, Math.max(min, amount));
  const ends = [clamp(value.from ?? min), clamp(value.to ?? max)];
  return (
    <fieldset className="range">
      <legend>{label}</legend>
      <Slider.Root
        value={ends}
        min={min}
        max={max}
        step={step}
        onValueChange={(next) => {
          const [from, to] = next as [number, number];
          onChange({ from: from <= min ? null : from, to: to >= max ? null : to });
        }}
      >
        <Slider.Control className="range-control">
          <Slider.Track className="range-track">
            <Slider.Indicator className="range-fill" />
            {["from", "to"].map((end, index) => (
              <Slider.Thumb key={end} index={index} className="range-thumb" getAriaLabel={() => `${label} ${end}`} getAriaValueText={(_, amount) => format(amount)} />
            ))}
          </Slider.Track>
        </Slider.Control>
      </Slider.Root>
      <div className="range-ends">
        <End label="From" value={value.from} onChange={(from) => onChange({ ...value, from })} />
        <End label="To" value={value.to} onChange={(to) => onChange({ ...value, to })} />
      </div>
    </fieldset>
  );
}

/** Takes effect when leaving the field or with Enter: half a number is not a filter. */
function End({ label, value, onChange }: { label: string; value: number | null; onChange: (value: number | null) => void }) {
  const [typed, setTyped] = useState<string>();
  const commit = () => {
    if (typed === undefined) return;
    const text = typed.trim().replace(",", ".");
    setTyped(undefined);
    if (text === "") onChange(null);
    else if (Number.isFinite(Number(text))) onChange(Number(text));
  };
  return (
    <TextField
      label={label}
      inputMode="decimal"
      placeholder="Any"
      value={typed ?? value?.toString() ?? ""}
      onChange={(event) => setTyped(event.target.value)}
      onBlur={commit}
      onKeyDown={(event) => event.key === "Enter" && commit()}
    />
  );
}
