import { Fragment, type ReactNode, useState } from "react";

import { useClosesOnBack } from "./back";
import { Button } from "./Button";
import { useOverlays } from "./overlays/load";
import { currentOpener } from "./overlays/opener";
import { reloadPage } from "./reloadPage";

export interface DialogProps {
  open: boolean;
  /** Called by the close button, Esc, the back button, a press outside, and dragging the sheet down. */
  onClose: () => void;
  title: string;
  children: ReactNode;
  actions?: ReactNode;
  /** "full": as wide as the screen has room for. "picture": over everything, for `PictureWindow`. */
  wide?: boolean | "full" | "picture";
  bare?: boolean;
}

/**
 * A window over the page; on a phone a sheet from below. The first field gets the focus, and the control that
 * opened the window gets it back. `children` are only there while it is open, so their state starts fresh.
 */
export function Dialog({ open, onClose, children, ...rest }: DialogProps) {
  const [shown, setShown] = useState(open);
  const [opener, setOpener] = useState<HTMLElement | null>(() => (open ? currentOpener() : null));
  // Opened again while it was still closing, it starts fresh too: nothing may stay from the time before.
  const [wasOpen, setWasOpen] = useState(open);
  const [time, setTime] = useState(0);
  if (open !== wasOpen) {
    setWasOpen(open);
    if (open) {
      setTime(time + 1);
      setOpener(currentOpener());
    }
  }
  if (open && !shown) {
    // It stays in the page until the closing movement is over.
    setShown(true);
  }
  useClosesOnBack(open, onClose);
  const { module: parts, failed } = useOverlays(shown);

  if (!shown) return null;
  if (!parts) return open ? <Waiting title={rest.title} failed={failed} onClose={onClose} /> : null;
  return <parts.Window open={open} onClose={onClose} onClosed={() => setShown(false)} opener={opener} {...rest}><Fragment key={time}>{children}</Fragment></parts.Window>;
}

/** The shape of the window while its part is on the way. */
export function Waiting({ title, failed, onClose }: { title: string; failed: boolean; onClose: () => void }) {
  return (
    <div className="waiting" role={failed ? "alert" : "status"}>
      <div className="waiting-box">
        {failed ? (
          <>
            <b>This part could not be loaded</b>
            <p>OpenYuGi was updated, or the connection was lost.</p>
            <Button onClick={onClose}>Close</Button>
            <Button look="main" onClick={() => void reloadPage()}>
              Reload the page
            </Button>
          </>
        ) : (
          <>
            <span className="spin" aria-hidden="true" />
            {title}
          </>
        )}
      </div>
    </div>
  );
}
