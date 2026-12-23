import "./overlays/menu.css";
import "./Combobox.css";

import { Combobox as Base } from "@base-ui/react/combobox";
import { useVirtualizer } from "@tanstack/react-virtual";
import { useRef } from "react";

import { fold } from "../data/text";
import { Icon } from "./Icon";
import { Thumb } from "./Row";

export interface Option {
  value: string;
  label: string;
  /** A second line, and also found by typing. */
  detail?: string;
  /** Address of a small picture before it. */
  picture?: string | undefined;
}

interface ComboboxProps {
  label: string;
  options: readonly Option[];
  value: string | null;
  onChange: (value: string | null) => void;
  placeholder?: string;
}

const ROW = 48;
const matches = (option: Option, query: string) => fold(`${option.label} ${option.detail ?? ""}`).includes(fold(query));

/** One of many, found by typing, e.g. a set. Long lists stay fast because only the rows in view exist. */
export function Combobox({ label, options, value, onChange, placeholder = "Any" }: ComboboxProps) {
  return (
    <Base.Root
      items={options}
      virtualized
      value={options.find((option) => option.value === value) ?? null}
      onValueChange={(option: Option | null) => onChange(option?.value ?? null)}
      itemToStringLabel={(option: Option) => option.label}
      isItemEqualToValue={(a: Option, b: Option) => a.value === b.value}
      filter={matches}
    >
      <div className="field">
        <Base.Label>{label}</Base.Label>
        <Base.InputGroup className="input">
          <Base.Input aria-label={label} placeholder={placeholder} autoCorrect="off" spellCheck={false} />
          {value !== null && <Base.Clear className="btn btn--quiet btn--icon" aria-label={`Clear ${label.toLowerCase()}`}><Icon name="close" /></Base.Clear>}
          <Base.Trigger className="btn btn--quiet btn--icon" aria-label={`Open ${label.toLowerCase()}`}><Icon name="down" /></Base.Trigger>
        </Base.InputGroup>
      </div>
      <Base.Portal>
        <Base.Positioner className="popup-place" sideOffset={6} collisionPadding={8}>
          <Base.Popup className="menu combo">
            <Base.Empty className="combo-empty">Nothing found</Base.Empty>
            <Base.List className="combo-list"><Options /></Base.List>
          </Base.Popup>
        </Base.Positioner>
      </Base.Portal>
    </Base.Root>
  );
}

function Options() {
  const shown = Base.useFilteredItems<Option>();
  const scroller = useRef<HTMLDivElement>(null);
  // oxlint-disable-next-line react/incompatible-library -- used only here, never handed to a memoized part
  const virtualizer = useVirtualizer({ count: shown.length, getScrollElement: () => scroller.current, estimateSize: () => ROW, overscan: 6 });
  return (
    <div ref={scroller} className="combo-scroll" style={{ height: Math.min(shown.length * ROW, ROW * 6.5) }}>
      <div className="combo-all" style={{ height: virtualizer.getTotalSize() }}>
        {virtualizer.getVirtualItems().map((row) => {
          const option = shown[row.index];
          return option && (
            <Base.Item key={option.value} index={row.index} value={option} className="menu-item" aria-setsize={shown.length} aria-posinset={row.index + 1} style={{ height: ROW, transform: `translateY(${row.start}px)` }}>
              {"picture" in option && <Thumb picture={option.picture} />}
              <span>{option.label}{option.detail && <small>{option.detail}</small>}</span>
              <Base.ItemIndicator className="combo-tick"><Icon name="check" /></Base.ItemIndicator>
            </Base.Item>
          );
        })}
      </div>
    </div>
  );
}
