import { type MouseEvent, type ReactNode, useState } from "react";

import { Button, IconButton } from "./Button";
import { Dialog } from "./Dialog";
import { Icon } from "./Icon";
import type { IconShape } from "./icons";
import { useOverlays } from "./overlays/load";

interface Entry {
  label: string;
  /** A second line, e.g. why an entry is off. */
  hint?: string;
  icon?: IconShape;
  danger?: boolean;
  /** For a choice: whether this one is chosen. */
  checked?: boolean;
  disabled?: boolean;
}
/** An action, a page to go to, or a line between groups. */
export type MenuEntry = (Entry & { onSelect: () => void; to?: undefined }) | (Entry & { to: string }) | "line";

interface MenuButtonProps {
  /** Name of the menu; also the name of an icon button. */
  label: string;
  entries: MenuEntry[];
  /** Text on the button. Without it the button is only an icon. */
  children?: ReactNode;
  icon?: IconShape;
  small?: boolean;
  onOpenChange?: (open: boolean) => void;
}

/** A button that opens a menu: below it, or above if there is no room. */
export function MenuButton({ label, entries, children, icon = "more", small = false, onOpenChange }: MenuButtonProps) {
  const [anchor, setAnchor] = useState<HTMLElement | null>(null);
  const show = (next: HTMLElement | null) => {
    setAnchor(next);
    onOpenChange?.(next !== null);
  };
  const common = {
    "aria-haspopup": "menu",
    "aria-expanded": anchor !== null,
    onClick: (event: MouseEvent<HTMLElement>) => show(anchor ? null : event.currentTarget),
  } as const;
  return (
    <>
      {children ? (
        <Button {...common} small={small} aria-label={label}>
          {children}
          <Icon name="down" />
        </Button>
      ) : (
        <IconButton {...common} icon={icon} label={label} />
      )}
      <MenuAt anchor={anchor} label={label} entries={entries} onClose={() => show(null)} />
    </>
  );
}

/** A menu at any element, e.g. at a tile that is held. Open while `anchor` is set. */
export function MenuAt({ anchor, label, entries, onClose }: { anchor: HTMLElement | null; label: string; entries: MenuEntry[]; onClose: () => void }) {
  const { module: parts, failed } = useOverlays(anchor !== null);
  if (!anchor) return null;
  if (parts) return <parts.MenuPopup anchor={anchor} label={label} entries={entries} onClose={onClose} />;
  // The same window as for a dialog says that it is coming, or that it failed.
  return failed ? <Dialog open title={label} onClose={onClose}>{null}</Dialog> : <span className="menu-waiting" role="status">{label}</span>;
}
