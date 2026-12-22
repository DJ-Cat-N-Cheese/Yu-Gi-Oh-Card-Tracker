import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { api, take } from "../../api/client";
import { messageOf } from "../../api/errors";
import { useChange } from "../../data/change";
import { timeWords } from "../../data/text";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { CheckBox, RadioList } from "../../ui/Field";
import { FileDrop } from "../../ui/FileDrop";
import { Icon } from "../../ui/Icon";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Progress } from "../../ui/Progress";
import { say } from "../../ui/say";
import { type Checked, countsOf, effectOf, madeQuery, type Mode, type Restored, sendBackup } from "./data";

export function Backup() {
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
  const before = useQuery(madeQuery).data;
  const make = useMutation({
    mutationFn: () => take(api.GET("/api/v1/backup/check", { params: { query: { images } } })),
    onSuccess: ({ problems }) => {
      if (problems.length > 0) return;
      const link = document.createElement("a");
      link.href = `/api/v1/backup/export?images=${images}`;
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
  const [done, setDone] = useState<{ files?: number; good: boolean; folder?: string | undefined }>();
  const check = useMutation({ mutationFn: (chosen: File) => sendBackup<Checked>(chosen, "replace", true, setSent) });
  const restore = useChange({
    send: (input: { file: File; mode: Mode }, once) => sendBackup<Restored>(input.file, input.mode, false, setSent, once),
    refreshes: [],
    onSaved: (saved) => {
      setAsking(false);
      setFile(undefined);
      check.reset();
      setDone({ good: saved?.verified !== false, ...(saved && { files: saved.restored_files }), folder: saved?.pre_restore_backup?.split(/[/\\]/).at(-1) });
    },
  });
  const choose = (chosen: File) => {
    setFile(chosen);
    setDone(undefined);
    setSent(0);
    restore.dismiss();
    check.mutate(chosen);
  };
  const plan = check.data;
  return (
    <section aria-labelledby="settings-restore">
      <h3 id="settings-restore">Restore</h3>
      {done && (
        <Note kind={done.good ? "warn" : "bad"}>
          <b>{done.good ? `Restored${done.files === undefined ? "" : `: ${done.files.toLocaleString("en-US")} files`}. Restart OpenYuGi now.` : "Not every file is right after restoring. Restart OpenYuGi and look before you go on."}</b>{" "}
          Until then it works with the old data.{done.folder && ` The old data is kept in the folder ${done.folder}.`}
        </Note>
      )}
      {!plan && !check.isPending && <FileDrop label="Choose a backup" hint="It is checked first. Nothing changes yet." accept=".zip" onFiles={([chosen]) => chosen && choose(chosen)} />}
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
      <Dialog
        open={asking}
        onClose={() => !restore.busy && setAsking(false)}
        title={mode === "replace" ? "Replace everything?" : "Add what is missing?"}
        actions={<><Button disabled={restore.busy} onClick={() => setAsking(false)}>Cancel</Button><Button look="confirm" busy={restore.busy} onClick={() => file && restore.run({ file, mode })}>Restore now</Button></>}
      >
        {restore.busy ? <Busy what={file?.name ?? ""} sent={sent} then="Restoring" /> : <p>{plan && effectOf(plan, mode)} {mode === "replace" && "The data of now is kept in a folder beside it. "}Then restart OpenYuGi.</p>}
        <NotSavedNote change={restore} />
      </Dialog>
    </section>
  );
}

function Busy({ what, sent, then }: { what: string; sent: number; then: string }) {
  return sent < 1 ? <Progress label={`Sending ${what}`} done={Math.round(sent * 100)} total={100} text={`${Math.round(sent * 100)}%`} /> : <Progress label={then} done={0} total={undefined} text="" />;
}
