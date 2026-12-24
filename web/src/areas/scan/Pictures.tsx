import { useState } from "react";

import type { ScanSession } from "../../data/scan";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Note } from "../../ui/Note";
import { List, Row } from "../../ui/Row";

import { useOlderCards, usePictureStep } from "./data";
import { ago } from "./list";
import { useNow } from "./useNow";

const picturesOf = (count: number): string => `${count} ${count === 1 ? "picture" : "pictures"}`;

const PROBLEMS: Record<string, string> = { no_card: "no card found", blurry: "blurry", not_named: "card not recognized", reader_preparing: "the exact reader was not ready" };

/** What the session has to say about its pictures and its file. Nothing while all is well. */
export function Pictures({ session: { pictures, counts, notice, asks_about_older: older } }: { session: ScanSession }) {
  const [open, setOpen] = useState(false);
  const decide = useOlderCards();
  const unread = pictures.filter(({ state }) => state === "unread");
  const later = pictures.filter(({ state, problem }) => state === "waiting" && problem === "reader_preparing").length;
  return (
    <>
      {unread.length > 0 && (
        <Note kind="warn" action={<Button look="quiet" small aria-haspopup="dialog" onClick={() => setOpen(true)}>Look</Button>}>
          <b>{picturesOf(unread.length)} could not be read.</b> No card was added for {unread.length === 1 ? "it" : "them"}.
        </Note>
      )}
      {later > 0 && <Note><b>{picturesOf(later)} will be read again</b> once the exact reader is ready.</Note>}
      {counts.pictures_missing > 0 && (
        <Note kind="warn"><b>The cards are saved, but {picturesOf(counts.pictures_missing)} of them could not be stored.</b>{counts.pictures_due > 0 && " This is tried again by itself."}</Note>
      )}
      {counts.pictures_unlinked > 0 && (
        <Note><b>{picturesOf(counts.pictures_unlinked)} belong{counts.pictures_unlinked === 1 && "s"} to no copy.</b> The cards were moved or sold before the pictures were stored. They are kept with the printing.</Note>
      )}
      {notice && <Note kind="warn">{notice}</Note>}
      {older && (
        <Note kind="warn" action={<><Button small busy={decide.busy} onClick={() => decide.run("take")}>Take them</Button><Button look="quiet" small onClick={() => decide.run("leave")}>Leave them</Button></>}>
          <b>Take over cards from the older scan page?</b> Some may be saved already, so check the list.
        </Note>
      )}
      <NotSavedNote change={decide} />
      <Dialog open={open && unread.length > 0} onClose={() => setOpen(false)} title="Pictures that could not be read">
        <PictureList pictures={unread} />
      </Dialog>
    </>
  );
}

/** Of pictures that could not be read, and of those that still wait: these can only be taken away. */
export function PictureList({ pictures }: { pictures: ScanSession["pictures"] }) {
  const step = usePictureStep();
  const now = useNow(30_000);
  return (
    <>
      <NotSavedNote change={step} />
      <List label="Pictures">
        {pictures.map(({ capture_id: id, picture_url: picture, problem, state, received_at: at }, index) => (
          <Row
            key={id} title={`Picture ${index + 1}`} detail={[ago(at, now), problem && (PROBLEMS[problem] ?? "not readable")].filter(Boolean).join(", ")}
            before={<a href={picture} target="_blank" rel="noreferrer" aria-label={`Picture ${index + 1}, large`}><img className="scan-unread" src={picture} alt="" loading="lazy" /></a>}
            actions={
              <span className="scan-row-actions">
                {state === "unread" && (
                  <>
                    <Button small onClick={() => step.run({ id, action: "ask" })}>To Review</Button>
                    <Button look="quiet" small onClick={() => step.run({ id, action: "try_again" })}>Read again</Button>
                  </>
                )}
                <Button look="danger" small onClick={() => step.run({ id, action: "discard" })}>Discard</Button>
              </span>
            }
          />
        ))}
      </List>
    </>
  );
}
