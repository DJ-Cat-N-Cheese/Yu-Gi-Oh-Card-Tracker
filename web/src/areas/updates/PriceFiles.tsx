import "./priceFiles.css";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useId, useState } from "react";

import { messageOf, ApiError } from "../../api/errors";
import { api, take } from "../../api/client";
import { useChange } from "../../data/change";
import { isRunning, type Job, jobsQuery } from "../../data/jobs";
import { timeWords } from "../../data/text";
import { Button, IconButton } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { CheckBox, DateField, TextField } from "../../ui/Field";
import { FileDrop } from "../../ui/FileDrop";
import { Fold } from "../../ui/Fold";
import { Icon } from "../../ui/Icon";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { JobStatus } from "../../ui/JobStatus";
import { List, Row } from "../../ui/Row";
import { say } from "../../ui/say";
import { Segmented } from "../../ui/Segmented";
import { fieldsReady, useField } from "../../ui/useField";
import { useDay } from "../../ui/useReadField";
import { type ImportResult, importsQuery, linkedPagesQuery, PRICES_IN, prices, sendImport, undoImport, undoLater, undoneWords, type Wanted } from "./priceImports";

type From = Wanted["from"];
const FROM: readonly { value: From; label: string }[] = [{ value: "file", label: "File" }, { value: "address", label: "Address" }, { value: "cards", label: "YGOPRODeck" }];

/** Prices by hand: from files, an address or the card database, and the last imports with their way back. */
export function PriceFiles() {
  const [window, setWindow] = useState(0);
  const [isOpen, setOpen] = useState(false);
  const title = useId();
  return (
    <section className="updates-files" aria-labelledby={title}>
      <h3 id={title}>Prices</h3>
      <Button small onClick={() => {
        setWindow(window + 1);
        setOpen(true);
      }}><Icon name="file" />Import prices</Button>
      <LinkedPages />
      <LastImports />
      <ImportWindow key={window} open={isOpen} onClose={() => setOpen(false)} />
    </section>
  );
}

const PAGES = "price_pages";
const pageResults = ({ loaded = 0, fresh = 0, failed = 0 }: Job["counts"]): string[] =>
  Object.entries({ loaded, "still fresh": fresh, failed }).filter(([, count]) => count > 0).map(([word, count]) => `${count.toLocaleString("en-US")} ${word}`);

/** What became of a page, what matters most first. */
const RESULTS = [["failed", "Failed"], ["loaded", "Loaded"], ["fresh", "Still fresh"]] as const;

/** The Cardmarket pages of all printings that have a link, one after the other. */
function LinkedPages() {
  const job = useQuery(jobsQuery).data?.jobs.find(({ kind }) => kind === PAGES);
  const { data } = useQuery(linkedPagesQuery(job?.ended_at));
  const load = useChange({ send: (_: null, once) => take(api.POST("/api/v1/prices/imports/pages", { headers: once })), refreshes: ["jobs"] });
  if (!data?.pages) return null;
  return (
    <>
      <NotSavedNote change={load} />
      <Button small busy={load.busy || (job !== undefined && isRunning(job))} onClick={() => load.run(null)}><Icon name="refresh" />Load {data.pages.toLocaleString("en-US")} Cardmarket {data.pages === 1 ? "page" : "pages"}</Button>
      {job && <JobStatus job={job} results={pageResults} />}
      {RESULTS.some(([result]) => data[result].count > 0) && (
        <Fold title={<>Each page {data.failed.count > 0 && <small>{data.failed.count.toLocaleString("en-US")} failed</small>}</>}>
          {RESULTS.filter(([result]) => data[result].count > 0).map(([result, word]) => (
            <section key={result} className="updates-files-result" aria-label={word}>
              <h4>{word} <small>{data[result].count.toLocaleString("en-US")}{data[result].pages.length < data[result].count && `, the first ${data[result].pages.length}`}</small></h4>
              <List label={word}>
                {data[result].pages.map(({ name, set_code: code, rarity, reason }, at) => <Row key={`${at} ${code}`} title={name} detail={[code, rarity, reason].filter(Boolean).join(", ")} />)}
              </List>
            </section>
          ))}
        </Fold>
      )}
    </>
  );
}

function LastImports() {
  const { data, error, refetch } = useQuery(importsQuery);
  const undo = useChange({ send: undoImport, refreshes: PRICES_IN, onSaved: (undone) => say(undoneWords(undone?.kept ?? 0)) });
  if (error && !data) return <Note kind="bad" action={<Button small onClick={() => void refetch()}>Try again</Button>}>{messageOf(error)}</Note>;
  if (!data?.length) return null;
  return (
    <Fold title="Last imports">
      <NotSavedNote change={undo} />
      <List label="Last imports">
        {data.map(({ id, name, at, prices: count, undone_at }) => (
          <Row
            key={id}
            title={name}
            detail={`${prices(count)} ${timeWords(at)}`}
            actions={undone_at ? <span className="small">Undone</span> : <Button small busy={undo.busy} onClick={() => undo.run(id)}>Undo</Button>}
          />
        ))}
      </List>
    </Fold>
  );
}

function ImportWindow({ open, onClose }: { open: boolean; onClose: () => void }) {
  const client = useQueryClient();
  const form = useId();
  const [from, setFrom] = useState<From>("file");
  const [files, setFiles] = useState<File[]>([]);
  const [noFile, setNoFile] = useState(false);
  const address = useField("", (text) => (/^https?:\/\/[^\s/]+\.[^\s]+$/i.test(text.trim()) ? undefined : "Enter an address that starts with https://"));
  const day = useDay({ past: true, optional: true });
  const [overwrite, setOverwrite] = useState(true);
  const [daily, setDaily] = useState(true);
  const [offers, setOffers] = useState(true);
  const [result, setResult] = useState<ImportResult>();
  const load = useChange({
    send: sendImport,
    refreshes: PRICES_IN,
    onSaved: (saved) => {
      const words = !saved ? "Imported" : saved.saved > 0 ? `${prices(saved.saved)} saved` : saved.unchanged > 0 && "These prices were there already";
      if (words) say(words, saved?.id ? { undo: undoLater(client, saved.id) } : {});
      if (saved && (saved.left_out > 0 || saved.files.some(({ problem }) => problem))) setResult(saved);
      else onClose();
    },
  });
  const [sent, setSent] = useState<Wanted>();
  const send = (wanted: Wanted) => {
    setSent(wanted);
    load.run(wanted);
  };
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (from === "file") setNoFile(files.length === 0);
    if (!fieldsReady(event.currentTarget, from === "address" ? [address, day] : [day]) || (from === "file" && files.length === 0)) return;
    const base = { day: day.value, overwrite };
    send(from === "cards" ? { ...base, from } : from === "file" ? { ...base, from, files, daily, offers } : { ...base, from, address: address.value.trim(), daily, offers });
  };
  if (result) return <LeftOut result={result} open={open} onClose={onClose} />;
  const code = load.problem?.error instanceof ApiError ? load.problem.error.code : undefined;
  return (
    <Dialog
      open={open}
      onClose={onClose}
      title="Import prices"
      actions={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button look="main" type="submit" form={form} busy={load.busy}>Import</Button>
        </>
      }
    >
      <form id={form} onSubmit={submit} noValidate>
        <Segmented label="From" value={from} options={FROM} onChange={setFrom} />
        {from === "file" && (
          <div className="updates-files-chosen">
            <FileDrop
              label="Choose files"
              hint="Prices in euros: Cardmarket price guide (JSON, CSV) or saved product pages (HTML)"
              accept=".json,.csv,.html,.htm"
              multiple
              onFiles={(more) => {
                setNoFile(false);
                setFiles([...files.filter((one) => !more.some(({ name }) => name === one.name)), ...more]);
              }}
            />
            {files.length > 0 && (
              <List label="Chosen files">
                {files.map((file) => (
                  <Row key={file.name} before={<Icon name="file" />} title={file.name} actions={<IconButton icon="close" label={`Remove ${file.name}`} onClick={() => setFiles(files.filter((one) => one !== file))} />} />
                ))}
              </List>
            )}
            <p className="field-error" role="alert">{noFile && "Choose a file first"}</p>
          </div>
        )}
        {from === "address" && <TextField label="Address" type="url" inputMode="url" autoComplete="off" placeholder="https://" {...address.props} />}
        {from === "cards" && <p className="small">The prices that came with the card database.</p>}
        <DateField label="Date" hint={from === "cards" ? "Empty: today" : "Empty: the date in the file, or today"} {...day.props} />
        <CheckBox label="Replace prices of that day" checked={overwrite} onChange={({ target }) => setOverwrite(target.checked)} />
        {from !== "cards" && (
          <Fold title="From product pages">
            <div className="updates-files-ticks">
              <CheckBox label="Prices" checked={daily} onChange={({ target }) => setDaily(target.checked)} />
              <CheckBox label="Offers" checked={offers} onChange={({ target }) => setOffers(target.checked)} />
            </div>
          </Fold>
        )}
        <div role="alert">
          {code === "currency_unknown" && sent && sent.from !== "cards" && (
            <Note kind="warn" action={<Button small onClick={() => send({ ...sent, currency: "EUR" })}>They are euros</Button>}>{messageOf(load.problem?.error)} Only euros can be imported.</Note>
          )}
          {code === "day_unknown" && <Note kind="warn">{messageOf(load.problem?.error)}</Note>}
        </div>
        {code !== "currency_unknown" && code !== "day_unknown" && <NotSavedNote change={load} />}
        {code === "site_refused" && from === "address" && <Note action={<Button small onClick={() => setFrom("file")}>Choose files</Button>}>Save the page in your browser and import the file.</Note>}
      </form>
    </Dialog>
  );
}

/** Only if something was left out. What was saved stands in the message with its Undo. */
function LeftOut({ result, open, onClose }: { result: ImportResult; open: boolean; onClose: () => void }) {
  const { saved, left_out: count, left_out_rows: rows, files } = result;
  const unread = files.filter(({ problem }) => problem);
  return (
    <Dialog open={open} onClose={onClose} title={`${prices(saved)} saved`} actions={<Button look="main" onClick={onClose}>Done</Button>}>
      <div className="updates-files-left">
        {unread.length > 0 && <List label="Files that were not read">{unread.map(({ name, problem }) => <Row key={name} title={name} detail={problem} />)}</List>}
        {count > 0 && (
          <>
            <p><b>{count.toLocaleString("en-US")} left out</b>{rows.length < count && `, the first ${rows.length}:`}</p>
            <List label="Left out">
              {rows.map(({ file, row, name, set_code, rarity, reason }, index) => (
                <Row key={`${file} ${row ?? ""} ${index}`} title={name || set_code || `Row ${row}`} detail={[[set_code, rarity].filter(Boolean).join(", "), reason].filter(Boolean).join(". ")} />
              ))}
            </List>
          </>
        )}
      </div>
    </Dialog>
  );
}
