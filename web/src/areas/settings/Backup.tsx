import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { api, take } from "../../api/client";
import { messageOf } from "../../api/errors";
import { useChange } from "../../data/change";
import { sizeWords, timeWords } from "../../data/text";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { CheckBox, RadioList } from "../../ui/Field";
import { FileDrop } from "../../ui/FileDrop";
import { Icon } from "../../ui/Icon";
import { Loading } from "../../ui/Loading";
import { useArrived } from "../../ui/useArrived";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Progress } from "../../ui/Progress";
import { List, Row } from "../../ui/Row";
import { say } from "../../ui/say";
import { type Checked, countsOf, effectOf, type Kept, keptQuery, madeQuery, type Mode, photosQuery, restoredQuery, sendBackup, type Waiting } from "./data";

export function Backup() {
  // What these add stands above buttons: a choice and a line under Download, a note above "Choose a backup".
  const photos = useQuery(photosQuery);
  const made = useQuery(madeQuery);
  const restored = useQuery(restoredQuery);
  const arrived = useArrived(photos.isPending, made.isPending, restored.isPending);
  if (!arrived) return <Loading lines={4} label="Loading the backup page" />;
  return (
    <>
      <Download />
      <Restore />
    </>
  );
}

const SHOWN = 5;

function Download() {
  const [images, setImages] = useState(true);
  const [withPhotos, setWithPhotos] = useState(true);
  const before = useQuery(madeQuery).data;
  const photos = useQuery(photosQuery).data;
  const make = useMutation({
    mutationFn: () => take(api.GET("/api/v1/backup/check", { params: { query: { images } } })),
    onSuccess: ({ problems }) => {
      if (problems.length > 0) return;
      const link = document.createElement("a");
      link.href = `/api/v1/backup/export?images=${images}&photos=${withPhotos}`;
      link.download = "";
      link.click();
      say("The download starts as soon as the backup is ready");
    },
  });
  const left = make.data?.left_out ?? [];
  return (
    <section aria-labelledby="settings-backup-get">
      <h3 id="settings-backup-get">Download</h3>
      <p className="small">Everything but passwords and keys, in one file.</p>
      <CheckBox label="With card pictures (large)" checked={images} onChange={({ target }) => setImages(target.checked)} />
      {photos !== undefined && photos.photos > 0 && (
        <CheckBox
          label={<>With {photos.photos === 1 ? "the photo of 1 scanned card" : `the photos of ${photos.photos.toLocaleString("en-US")} scanned cards`} to check ({sizeWords(photos.photo_bytes)})<br /><small>{photos.photos === 1 ? "It" : "They"} can show what is around the card.</small></>}
          checked={withPhotos}
          onChange={({ target }) => setWithPhotos(target.checked)}
        />
      )}
      <Button look="main" busy={make.isPending} onClick={() => make.mutate()}><Icon name="download" />Download backup</Button>
      <div role="alert">
        {make.error && <Note kind="bad">{messageOf(make.error)}</Note>}
        {make.data && make.data.problems.length > 0 && <Note kind="bad">No backup yet: your earlier changes of the card catalog are still being moved. Try again in a few minutes.</Note>}
        {left.length > 0 && (
          <Note kind="warn">
            <b>Not in the backup, because of their names:</b> {left.slice(0, SHOWN).map(({ path }) => path).join(", ")}{left.length > SHOWN && ` and ${left.length - SHOWN} more`}. Rename them and download again.
          </Note>
        )}
      </div>
      {before?.file && before.created_at && <p className="small">OpenYuGi made one by itself {timeWords(before.created_at)}: data/backups/{before.file}</p>}
    </section>
  );
}

function Restore() {
  const [file, setFile] = useState<File>();
  const [sent, setSent] = useState(0);
  const [mode, setMode] = useState<Mode>("replace");
  const [asking, setAsking] = useState(false);
  const [goingBack, setGoingBack] = useState<string>();
  const [waiting, setWaiting] = useState<{ id?: string; byHand: boolean }>();
  const last = useQuery(restoredQuery).data?.last;
  // A restored backup loads the page anew; it is still here only if that failed.
  const isWaiting = waiting !== undefined && last?.id !== waiting.id;
  const check = useMutation({ mutationFn: (chosen: File) => sendBackup<Checked>(chosen, "replace", true, setSent) });
  const restore = useChange({
    send: (input: { file: File; mode: Mode }, once) => sendBackup<Waiting>(input.file, input.mode, false, setSent, once),
    refreshes: ["settings"],
    onSaved: (saved) => {
      setAsking(false);
      setFile(undefined);
      check.reset();
      setWaiting({ ...(saved && { id: saved.id }), byHand: saved?.restarts === false });
    },
  });
  const back = useChange({
    send: (folder: string, once) => take(api.POST("/api/v1/backup/go-back", { body: { folder }, headers: once })),
    refreshes: ["settings"],
    onSaved: (saved) => {
      setGoingBack(undefined);
      setWaiting({ ...(saved && { id: saved.id }), byHand: saved?.restarts === false });
    },
  });
  const choose = (chosen: File) => {
    setFile(chosen);
    setWaiting(undefined);
    setSent(0);
    restore.dismiss();
    check.mutate(chosen);
  };
  const plan = check.data;
  return (
    <section aria-labelledby="settings-restore">
      <h3 id="settings-restore">Restore</h3>
      {isWaiting && (waiting.byHand ? <Note kind="warn"><b>Start OpenYuGi again now.</b> The backup is restored then.</Note> : <Progress label="Restoring. OpenYuGi starts again by itself" done={0} total={undefined} text="" />)}
      {!isWaiting && !plan && last && (
        <Note kind={last.ok ? "good" : "bad"} action={last.can_go_back && <Button small onClick={() => setGoingBack(last.kept_in!)}><Icon name="undo" />Go back to the data from before</Button>}>
          <b>{last.ok ? (last.mode === "back" ? "Went back" : "Restored") : last.mode === "back" ? "Did not go back" : "Not restored"} {timeWords(last.at)}{last.ok ? `: ${(last.files ?? 0).toLocaleString("en-US")} ${last.files === 1 ? "file" : "files"}.` : `. ${last.error}.`}</b>
          {last.kept_in ? ` The data from before is in the folder ${last.kept_in}.` : !last.ok && !last.files && last.mode !== "merge" && " Nothing was changed."}
        </Note>
      )}
      {!isWaiting && !plan && !check.isPending && <FileDrop label="Choose a backup" hint="It is checked first. Nothing changes yet." accept=".zip" onFiles={([chosen]) => chosen && choose(chosen)} />}
      {!asking && <NotSavedNote change={restore} />}
      {!asking && restore.busy && <Busy what={file?.name ?? ""} sent={sent} then="Restoring" />}
      {check.isPending && <Busy what={file?.name ?? ""} sent={sent} then="Checking" />}
      <div role="alert">{check.error && <Note kind="bad">{file?.name} cannot be used. {messageOf(check.error)}</Note>}</div>
      {plan && (
        <>
          <p><b>{file?.name}</b>{plan.bundle_created_at && `, made ${timeWords(plan.bundle_created_at)}`}</p>
          <table className="settings-counts">
            <thead><tr><th scope="col"><span className="sr">What</span></th><th scope="col">Backup</th><th scope="col">Now</th></tr></thead>
            <tbody>{countsOf(plan).map(({ label, there, here }) => <tr key={label}><th scope="row">{label}</th><td>{there.toLocaleString("en-US")}</td><td>{here.toLocaleString("en-US")}</td></tr>)}</tbody>
          </table>
          <RadioList label="How" value={mode} onChange={setMode} options={[{ value: "replace", label: "Replace everything" }, { value: "merge", label: "Only add what is missing" }]} />
          <p className="small">{effectOf(plan, mode)}</p>
          <div className="settings-line">
            <Button disabled={restore.busy} onClick={() => {
              setFile(undefined);
              check.reset();
            }}>Cancel</Button>
            <Button look="danger" disabled={restore.busy} onClick={() => setAsking(true)}>Restore</Button>
          </div>
        </>
      )}
      {!isWaiting && !plan && <Before onGoBack={setGoingBack} />}
      <Dialog
        open={goingBack !== undefined}
        onClose={() => !back.busy && setGoingBack(undefined)}
        title="Go back to the data from before?"
        actions={<><Button disabled={back.busy} onClick={() => setGoingBack(undefined)}>Cancel</Button><Button look="confirm" busy={back.busy} onClick={() => goingBack !== undefined && back.run(goingBack)}>Go back now</Button></>}
      >
        <p>Everything becomes as it was before that. The data of now is kept too, so you can change your mind again. OpenYuGi starts again by itself, and every open page is loaded again.</p>
        <NotSavedNote change={back} />
      </Dialog>
      <Dialog
        open={asking}
        onClose={() => !restore.busy && setAsking(false)}
        title={mode === "replace" ? "Replace everything?" : "Add what is missing?"}
        actions={<><Button disabled={restore.busy} onClick={() => setAsking(false)}>Cancel</Button><Button look="confirm" busy={restore.busy} onClick={() => file && restore.run({ file, mode })}>Restore now</Button></>}
      >
        {restore.busy ? <Busy what={file?.name ?? ""} sent={sent} then="Restoring" /> : <p>{plan && effectOf(plan, mode)} {mode === "replace" && "The data of now is kept in a folder beside it. "}OpenYuGi starts again by itself, and every open page is loaded again.</p>}
        <NotSavedNote change={restore} />
      </Dialog>
    </section>
  );
}

/** The data from before each restore: a whole copy every time, so it adds up. */
function Before({ onGoBack }: { onGoBack: (folder: string) => void }) {
  const folders = useQuery(keptQuery).data ?? [];
  const [asked, setAsked] = useState<Kept>();
  const remove = useChange({
    send: ({ folder }: Kept, once) => take(api.DELETE("/api/v1/backup/kept", { params: { query: { folder } }, headers: once })),
    refreshes: ["settings"],
    onSaved: () => {
      setAsked(undefined);
      say("Deleted");
    },
  });
  const close = () => {
    if (remove.busy) return;
    remove.dismiss();
    setAsked(undefined);
  };
  if (folders.length === 0) return null;
  const all = folders.reduce((sum, { bytes }) => sum + bytes, 0);
  return (
    <div className="settings-before">
      <h4>Data from before</h4>
      <p className="small">{folders.length === 1 ? "1 folder" : `${folders.length} folders`}, {sizeWords(all)}. Each is a whole copy and stays until you delete it.</p>
      <List label="Data from before">
        {folders.map((one) => {
          const when = timeWords(one.at).replace(/^on /, "");
          return (
            <Row
              key={one.folder}
              title={`Until ${when}`}
              detail={`${sizeWords(one.bytes)}, ${one.folder}`}
              actions={
                <span className="settings-line">
                  <Button small onClick={() => onGoBack(one.folder)}>Go back<span className="sr"> to {when}</span></Button>
                  <Button small look="quiet" onClick={() => setAsked(one)}>Delete<span className="sr"> {when}</span></Button>
                </span>
              }
            />
          );
        })}
      </List>
      <Dialog
        open={asked !== undefined}
        onClose={close}
        title="Delete this data for good?"
        actions={<><Button disabled={remove.busy} onClick={close}>Cancel</Button><Button look="danger" busy={remove.busy} onClick={() => asked && remove.run(asked)}>Delete</Button></>}
      >
        <p>{asked && `This is everything as it was until ${timeWords(asked.at).replace(/^on /, "")} (${sizeWords(asked.bytes)}).`} You can then not go back to it any more. The data of now stays.</p>
        <NotSavedNote change={remove} />
      </Dialog>
    </div>
  );
}

function Busy({ what, sent, then }: { what: string; sent: number; then: string }) {
  return sent < 1 ? <Progress label={`Sending ${what}`} done={Math.round(sent * 100)} total={100} text={`${Math.round(sent * 100)}%`} /> : <Progress label={then} done={0} total={undefined} text="" />;
}
