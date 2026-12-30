import { Dialog } from "@base-ui/react/dialog";
import { Drawer } from "@base-ui/react/drawer";
import { type ReactNode, type RefObject, useCallback, useRef, useState } from "react";

import { Icon } from "../Icon";
import { catchFocus, useKeepFocus, yieldFocus } from "./keepFocus";
import { focusAfter, isByTouch } from "./opener";

export interface WindowProps {
  title: string;
  onClose: () => void;
  /** Buttons at the end, the most important one last. */
  actions?: ReactNode;
  /** Wider, for lists and previews. */
  wide?: boolean | "full" | "picture" | undefined;
  /** No heading to see; it is still read out. For windows that start with a search field. */
  bare?: boolean | undefined;
  opener: HTMLElement | null;
  open: boolean;
  onClosed: () => void;
  children: ReactNode;
}

const PHONE = "(max-width: 699px)";
const FIELD = "[data-first], input:not([type=hidden], [type=file], :disabled), select:not(:disabled), textarea:not(:disabled)";

/** Centred, or a sheet from below on a phone. Which one is decided when it opens. */
export function Window(props: WindowProps) {
  const [sheet] = useState(() => props.wide !== "picture" && window.matchMedia(PHONE).matches);
  const popup = useRef<HTMLDivElement>(null);
  useKeepFocus(popup);
  const place = useCallback((element: HTMLDivElement | null) => {
    popup.current = element;
    if (!element) return;
    yieldFocus(element);
    catchFocus(element);
  }, []);
  const Parts = sheet ? Drawer : Dialog;
  const { open, onClose, onClosed, wide, opener } = props;

  const root = {
    open,
    onOpenChange: (next: boolean) => {
      // While the sign-in window is above it, keys and presses are not meant for this one.
      if (!next && !document.querySelector("dialog:modal")) onClose();
    },
    onOpenChangeComplete: (next: boolean) => {
      if (!next) onClosed();
    },
  };
  const focus = {
    // On touch the window itself takes the focus, so that the keyboard does not jump up; not where somebody came to type.
    // Not at all where somebody already put it, inside this window: what they type next would land elsewhere. The window
    // itself is nobody's choice: it can have the focus before this, and the first field still gets it. At once, then: the
    // library would bring it there a moment later also if somebody is in another field by then.
    initialFocus: () => {
      const now = document.activeElement;
      const field = isByTouch() && !props.bare ? null : firstField(popup);
      if (now === popup.current) field?.focus();
      return popup.current?.contains(now) ? false : (field ?? popup.current);
    },
    finalFocus: () => focusAfter(opener),
  };
  const className = wide ? `dialog dialog--${wide === true ? "wide" : wide}` : "dialog";
  if (sheet) {
    return (
      <Drawer.Root {...root}>
        <Drawer.Portal>
          <Drawer.Backdrop className="backdrop" />
          <Drawer.Viewport className="sheet-place">
            <Drawer.Popup ref={place} className={`${className} sheet`} {...focus}>
              <span className="grip" aria-hidden="true" />
              <Drawer.Content className="sheet-content">
                <Inside {...props} Parts={Parts} />
              </Drawer.Content>
            </Drawer.Popup>
          </Drawer.Viewport>
        </Drawer.Portal>
      </Drawer.Root>
    );
  }
  return (
    <Dialog.Root {...root}>
      <Dialog.Portal>
        <Dialog.Backdrop className="backdrop" />
        <Dialog.Popup ref={place} className={className} {...focus}>
          <Inside {...props} Parts={Parts} />
        </Dialog.Popup>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

const firstField = (popup: RefObject<HTMLElement | null>) => popup.current?.querySelector<HTMLElement>(FIELD) ?? null;

function Inside({ title, bare, actions, children, Parts }: WindowProps & { Parts: typeof Dialog | typeof Drawer }) {
  return (
    <>
      <div className={bare ? "dialog-head dialog-head--bare" : "dialog-head"}>
        <Parts.Title className={bare ? "sr" : undefined}>{title}</Parts.Title>
        <Parts.Close className="btn btn--quiet btn--icon" aria-label="Close" data-tip="Close">
          <Icon name="close" />
        </Parts.Close>
      </div>
      {children}
      {actions && <div className="actions">{actions}</div>}
    </>
  );
}
