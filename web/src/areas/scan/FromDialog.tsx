import { useState } from "react";

import { cardsOf, type Item } from "../../data/scan";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { WhereFrom } from "../../ui/WhereFrom";

/** From which opened product cards are, for one or several. */
export function FromDialog({ items: now, onClose, onDone }: { items: readonly Item[] | undefined; onClose: () => void; onDone?: () => void }) {
  const [last, setLast] = useState(now); // stays while the window closes
  if (now && now !== last) setLast(now);
  const items = now ?? last;
  return (
    <Dialog open={now !== undefined} onClose={onClose} title={`From which product${items?.length === 1 ? ` is ${items[0]!.name ?? "this card"}` : ` are ${cardsOf(items?.length ?? 0)}`}?`} actions={<Button onClick={onClose}>Cancel</Button>}>
      {items && <WhereFrom cards={items} onDone={() => { onClose(); onDone?.(); }} />}
    </Dialog>
  );
}
