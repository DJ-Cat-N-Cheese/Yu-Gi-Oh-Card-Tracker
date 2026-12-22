import { api, take } from "../api/client";
import { onceKnown, type Opening, type Pack, useAsOpened, useLedgerChange } from "../data/openings";
import { Button } from "./Button";
import { Dialog } from "./Dialog";
import { NotSavedNote } from "./NotSavedNote";

const cards = (count: number) => `${count} ${count === 1 ? "card" : "cards"}`;

/** A pack with fewer cards than usual: either it held no more, or some are missing. */
export function EndPackDialog({ open, opening: { id }, pack: now, onClose }: { open: boolean; opening: Pick<Opening, "id">; pack: Pack | undefined; onClose: () => void }) {
  const pack = useAsOpened(open, now);
  const end = useLedgerChange(
    ({ number, actual }: { number: number; actual: number | undefined; say: string }, key) =>
      take(api.PUT("/api/v1/openings/{opening_id}/packs/{pack}", { params: { path: { opening_id: id, pack: number } }, body: { closed: true, ...(actual !== undefined && { actual_cards: actual }) }, headers: key })),
    ({ say }) => say, onClose,
  );
  if (!pack) return null;
  const { pack: number, recorded, undecided, size } = pack;
  const held = recorded + undecided; // a card in Review lies in this pack too
  const missing = size === null ? 0 : Math.max(0, size - held);
  return (
    <Dialog
      open={open} onClose={onClose} title={`End pack ${number} with ${cards(held)}?`}
      actions={
        <>
          <Button onClick={onClose}>Cancel</Button>
          {missing > 0 && <Button busy={end.busy} onClick={() => onceKnown(end)({ number, actual: undefined, say: `Pack ${number} ended, ${cards(missing)} not recorded` })}>{missing} {missing === 1 ? "is" : "are"} missing</Button>}
          {held > 0 && <Button look="main" busy={end.busy} onClick={() => onceKnown(end)({ number, actual: size === null ? undefined : held, say: `Pack ${number} ended with ${cards(held)}` })}>It held only {held}</Button>}
        </>
      }
    >
      <NotSavedNote change={end} />
      <p>{missing > 0 ? `A pack usually has ${size}. Missing cards keep their share of the cost.` : "The next card starts a new pack."}</p>
      {undecided > 0 && <p>{cards(undecided)} of it {undecided === 1 ? "waits" : "wait"} in Review.</p>}
    </Dialog>
  );
}
