import "./Chip.css";

import { type ReactNode, useState } from "react";

import { Icon } from "./Icon";
import type { IconShape } from "./icons";
import { MenuAt, type MenuEntry } from "./Menu";

export function Chips({ label, children }: { label: string; children: ReactNode }) {
  return <div className="chips" role="group" aria-label={label}>{children}</div>;
}

/** Something that is on or off. */
export function Chip({ on, onChange, icon, disabled, children }: { on: boolean; onChange: (on: boolean) => void; icon?: IconShape; disabled?: boolean; children: ReactNode }) {
  return (
    <button type="button" className="chip" aria-pressed={on} disabled={disabled} onClick={() => onChange(!on)}>
      {icon && <Icon name={icon} />}
      <span>{children}</span>
    </button>
  );
}

/** One of a few with a menu, e.g. "Owned", "All cards". `on`: it leaves something out. */
export function MenuChip({ label, on, entries, children }: { label: string; on: boolean; entries: MenuEntry[]; children: string }) {
  const [anchor, setAnchor] = useState<HTMLElement | null>(null);
  return (
    <>
      <button type="button" className={on ? "chip chip--on" : "chip"} aria-label={children === label ? label : `${label}: ${children}`} aria-haspopup="menu" aria-expanded={anchor !== null} onClick={(event) => setAnchor(anchor ? null : event.currentTarget)}>
        <span>{children}</span>
        <Icon name="down" />
      </button>
      <MenuAt anchor={anchor} label={label} entries={entries} onClose={() => setAnchor(null)} />
    </>
  );
}

interface FilterChipProps {
  /** `Rarity` */
  label: string;
  /** What is chosen, `Ultra Rare`. Without it the chip only opens the choice. */
  value: string | undefined;
  onOpen: () => void;
  onClear: () => void;
}

/** A filter: opens its choice, and once set it can be cleared with a button of its own. */
export function FilterChip({ label, value, onOpen, onClear }: FilterChipProps) {
  if (value === undefined) {
    return (
      <button type="button" className="chip" aria-haspopup="dialog" onClick={onOpen}>
        <span>{label}</span>
        <Icon name="down" />
      </button>
    );
  }
  return (
    <span className="chipset">
      <button type="button" aria-haspopup="dialog" onClick={onOpen}><span className="sr">{label}: </span>{value}</button>
      <button type="button" aria-label={`Clear ${label.toLowerCase()}`} data-tip="Clear" onClick={onClear}><Icon name="close" /></button>
    </span>
  );
}
