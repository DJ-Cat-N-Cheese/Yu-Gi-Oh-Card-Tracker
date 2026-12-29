import "./menu.css";

import { Menu } from "@base-ui/react/menu";
import { useState } from "react";
import { useNavigate } from "react-router";

import { useClosesOnBack } from "../back";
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
  useClosesOnBack(open, () => setOpen(false));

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
        if (!next) onClose();
      }}
    >
      <Menu.Portal>
        <Menu.Positioner anchor={anchor} align="end" sideOffset={6} collisionPadding={8} className="popup-place">
          <Menu.Popup
            className="menu"
            aria-label={label}
            finalFocus={() => (isBehindWindow(anchor) ? false : focusAfter(anchor))}
            onKeyDown={(event) => {
              // Else the focus goes on into the page behind, and the menu stays open over it.
              if (event.key !== "Tab") return;
              event.preventDefault();
              setOpen(false);
            }}
          >
            {entries.map((entry, index) =>
              entry === "line" ? (
                <Menu.Separator key={`line-${index}`} className="menu-line" />
              ) : (
                <Entry
                  key={entry.label}
                  entry={entry}
                  onChosen={() => {
                    // At once, not when the menu has faded out: who leaves the page before that would lose the choice.
                    openedFrom(anchor);
                    if (entry.to === undefined) entry.onSelect();
                    else void navigate(entry.to);
                  }}
                />
              ),
            )}
          </Menu.Popup>
        </Menu.Positioner>
      </Menu.Portal>
    </Menu.Root>
  );
}

/** The entry has opened a window; the focus stays in it. */
const isBehindWindow = (element: HTMLElement) => element.closest('[inert], [aria-hidden="true"]') !== null;

function Entry({ entry, onChosen }: { entry: Exclude<MenuEntry, "line">; onChosen: () => void }) {
  const common = { className: entry.danger ? "menu-item danger" : "menu-item", disabled: entry.disabled ?? false, onClick: onChosen };
  const text = (
    <span>
      {entry.label}
      {entry.hint && <small>{entry.hint}</small>}
    </span>
  );
  if (entry.checked === undefined) {
    return (
      <Menu.Item {...common}>
        {entry.icon && <Icon name={entry.icon} />}
        {text}
      </Menu.Item>
    );
  }
  return (
    <Menu.CheckboxItem {...common} checked={entry.checked} closeOnClick>
      <span className="menu-check">{entry.checked && <Icon name="check" />}</span>
      {text}
    </Menu.CheckboxItem>
  );
}
