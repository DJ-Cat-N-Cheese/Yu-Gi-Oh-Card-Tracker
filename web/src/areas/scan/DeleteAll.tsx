import { useEffect, useRef, useState } from "react";

import { cardsOf, type Item } from "../../data/scan";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import type { useClear } from "./data";
import { leaving } from "./list";

/** Everything off the list, open questions too, after one question. `clear` belongs to the page: with the last card this button goes, too. */
export function DeleteAll({ items, clear, onDelete }: { items: readonly Item[]; clear: ReturnType<typeof useClear>; onDelete: () => void }) {
  const [asking, setAsking] = useState(false);
  const { count, text } = leaving(items);
  const isPressed = useRef(false);
  // With the last card the button goes, and the focus with it.
  useEffect(() => () => {
    if (isPressed.current) setTimeout(() => document.activeElement === document.body && document.querySelector<HTMLElement>("#content h1, #content")?.focus({ preventScroll: true }));
  }, []);
  return (
    <>
      <span className="scan-delete-all"><Button look="quiet" small aria-haspopup="dialog" busy={clear.busy} onClick={() => setAsking(true)}>Delete all</Button></span>
      <Dialog
        open={asking} onClose={() => setAsking(false)} title="Delete all scanned cards?"
        actions={<><Button onClick={() => setAsking(false)}>Cancel</Button><Button look="confirm" onClick={() => { isPressed.current = true; setAsking(false); onDelete(); clear.run({ count, everything: true }); }}>Delete {cardsOf(count)}</Button></>}
      >
        <p>{text} Saved cards stay in your collection.</p>
      </Dialog>
    </>
  );
}
