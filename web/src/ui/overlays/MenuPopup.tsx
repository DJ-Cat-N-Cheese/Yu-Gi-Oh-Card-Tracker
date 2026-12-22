import "./menu.css";

import { Menu } from "@base-ui/react/menu";
import { useRef, useState } from "react";
import { useNavigate } from "react-router";

import { Icon } from "../Icon";
import type { MenuEntry } from "../Menu";
import { focusAfter, openedFrom } from "./opener";

export interface MenuPopupProps {
  anchor: HTMLElement;
  label: string;
  entries: MenuEntry[];
  onClose: () => void;
}

export function MenuPopup({ anchor, label, entries, onClose }: MenuPopupProps) {
  const navigate = useNavigate();
  const [open, setOpen] = useState(true);
  const chosen = useRef<() => void>(undefined);

  return (
    <Menu.Root
      open={open}
      modal={false}
      onOpenChange={(next, { event, reason }) => {
        // The button that opened the menu also closes it; without this it would open again at once.
        if (reason === "outside-press" && event.target instanceof Node && anchor.contains(event.target)) return;
        setOpen(next);
      }}
      onOpenChangeComplete={(next) => {
        if (next) return;
        onClose();
        openedFrom(anchor);
        chosen.current?.();
      }}
    >
      <Menu.Portal>
        <Menu.Positioner anchor={anchor} align="end" sideOffset={6} collisionPadding={8} className="popup-place">
          <Menu.Popup className="menu" aria-label={label} finalFocus={() => focusAfter(anchor)}>
            {entries.map((entry, index) =>
              entry === "line" ? (
                <Menu.Separator key={`line-${index}`} className="menu-line" />
              ) : (
                <Menu.Item
                  key={entry.label}
                  className={entry.danger ? "menu-item danger" : "menu-item"}
                  disabled={entry.disabled ?? false}
                  onClick={() => (chosen.current = entry.to === undefined ? entry.onSelect : () => void navigate(entry.to))}
                >
                  {entry.icon && <Icon name={entry.icon} />}
                  <span>
                    {entry.label}
                    {entry.hint && <small>{entry.hint}</small>}
                  </span>
                </Menu.Item>
              ),
            )}
          </Menu.Popup>
        </Menu.Positioner>
      </Menu.Portal>
    </Menu.Root>
  );
}
