import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { api, take } from "../../api/client";
import { useChange } from "../../data/change";
import { isRunning, jobsQuery } from "../../data/jobs";
import { sayDone } from "../../data/undo";
import { BeforeAfter } from "../../ui/BeforeAfter";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { CheckBox, Select } from "../../ui/Field";
import { counted } from "../../ui/Figures";
import { Fold } from "../../ui/Fold";
import { Icon } from "../../ui/Icon";
import { JobStatus } from "../../ui/JobStatus";
import { LoadingRows } from "../../ui/Loading";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { List, Row } from "../../ui/Row";
import { say } from "../../ui/say";
import { useArrived } from "../../ui/useArrived";
import { catalogQuery, LOOK_FOR_PICTURES, picturesQuery, repairQuery } from "./data";
import { missingPictures, sourceLines } from "./pictures";
import { PriceFiles } from "./PriceFiles";
import { importsQuery, linkedPagesQuery, PAGES } from "./priceImports";
import { SetPictures } from "./SetPictures";
import { whenShort, withoutNotSaved } from "./words";

const LANGUAGES = new Intl.DisplayNames("en", { type: "language" });

export function ByHand() {
  const { data: catalog, isPending } = useQuery(catalogQuery);
  const languages = catalog?.languages ?? ["en"];
  // Every part stands above the buttons of the next one.
  const jobs = useQuery(jobsQuery);
  const endOf = (kind: string) => jobs.data?.jobs.find((job) => job.kind === kind)?.ended_at;
  const pages = useQuery({ ...linkedPagesQuery(endOf(PAGES)), enabled: !jobs.isPending });
  const pictures = useQuery({ ...picturesQuery(endOf("image_sync")), enabled: !jobs.isPending });
  const arrived = useArrived(isPending, jobs.isPending, pages.isPending, pictures.isPending, useQuery(importsQuery).isPending);
  if (!arrived) return <LoadingRows label="Loading" />;
  return (
    <div className="updates-by-hand">
      <PriceFiles />
      <Pictures />
      <SetPictures />
      <Repair />
      <DownloadAgain languages={languages} />
      <DoubledCards languages={languages} />
    </div>
  );
}

function Pictures() {
  const [large, setLarge] = useState(true);
  const job = useQuery(jobsQuery).data?.jobs.find(({ kind }) => kind === "image_sync");
  const isBusy = job !== undefined && isRunning(job);
  const { data } = useQuery(picturesQuery(job?.ended_at));
  const start = useChange(LOOK_FOR_PICTURES);
  const report = data?.report;
  return (
    <section aria-labelledby="by-hand-pictures">
      <h3 id="by-hand-pictures">Card pictures</h3>
      <NotSavedNote change={start} />
      <div className="updates-by-hand-line">
        <Button small busy={isBusy || start.busy} onClick={() => start.run({ dry_run: false, high_res: large })}><Icon name="download" />Download missing<span className="sr"> card pictures</span></Button>
        <Button small look="quiet" disabled={isBusy} onClick={() => start.run({ dry_run: true, high_res: large })}><Icon name="search" />Only look</Button>
        <CheckBox label="Large ones too" checked={large} onChange={({ target }) => setLarge(target.checked)} />
      </div>
      {job && <JobStatus job={job} results={({ downloaded }) => (downloaded ? [counted(downloaded, "picture")] : [])} />}
      {report && !isBusy && (
        <>
          <p className="small">{report.images.present_files.toLocaleString("en-US")} here, {report.images.files_to_fetch.toLocaleString("en-US")} {report.dry_run ? "to download" : "were missing"}</p>
          <Fold title="Where they come from">
            <List label="Where they come from">{sourceLines(report).map(({ name, images, printings }) => <Row key={name} title={name} detail={printings > 0 ? counted(printings, "printing") : undefined} figure={images || undefined} />)}</List>
          </Fold>
          {missingPictures(report).map(({ title, total, lines }) => (
            <Fold key={title} title={`${title} (${total})`}>
              <List label={title}>{lines.map(({ key, name, detail }) => <Row key={key} title={name} detail={detail} />)}</List>
            </Fold>
          ))}
        </>
      )}
    </section>
  );
}

/** Also happens by itself after every update. What it did stands under "What changed". */
function Repair() {
  const { data } = useQuery(repairQuery);
  const repair = useChange({
    send: (_: object, once) => take(api.POST("/api/v1/updates/catalog/repair", { headers: once })),
    refreshes: ["updates", "app", "collections", "decks"],
    onSaved: (output) => say(output?.corrected ? `${counted(output.corrected, "entry")} corrected` : "Nothing to correct"),
  });
  const last = data?.last;
  return (
    <section aria-labelledby="by-hand-repair">
      <h3 id="by-hand-repair">Wrong rarities and codes</h3>
      <NotSavedNote change={{ ...repair, problem: repair.problem && { ...repair.problem, text: withoutNotSaved(repair.problem.text) } }} />
      <div className="updates-by-hand-line">
        <Button small busy={repair.busy} onClick={() => repair.run({})}><Icon name="check" />Repair now</Button>
        <span className="small" role="status">{repair.busy ? "Repairing. This can take a minute." : last && !last.undone && `${counted(last.corrected, "entry")} corrected, ${whenShort(last.at)}`}</span>
      </div>
    </section>
  );
}

function DownloadAgain({ languages }: { languages: readonly string[] }) {
  const [language, setLanguage] = useState("en");
  const [asking, setAsking] = useState(false);
  const download = useChange({
    send: (body: { language: string }, once) => take(api.POST("/api/v1/db/refresh", { body, headers: once })),
    refreshes: ["app", "updates"],
    onSaved: (output) => {
      setAsking(false);
      const left = output?.unreleased_skipped ? `. Not released yet, left out: ${counted(output.unreleased_skipped, "printing")}` : "";
      say(output ? `Downloaded: ${counted(output.cards, "card")}${left}` : "Downloaded");
    },
  });
  return (
    <section aria-labelledby="by-hand-download">
      <h3 id="by-hand-download">Whole card database</h3>
      <div className="updates-by-hand-line">
        {languages.length > 1 && <LanguageSelect languages={languages} value={language} onChange={setLanguage} />}
        <Button small onClick={() => setAsking(true)}><Icon name="download" />Download again</Button>
      </div>
      <Dialog
        open={asking}
        onClose={() => setAsking(false)}
        title="Download the card database again?"
        actions={
          <>
            <Button onClick={() => setAsking(false)}>Cancel</Button>
            <Button look="confirm" busy={download.busy} onClick={() => download.run({ language })}>Download</Button>
          </>
        }
      >
        {/* A download saves nothing of yours. */}
        <NotSavedNote change={{ ...download, problem: download.problem && { ...download.problem, text: withoutNotSaved(download.problem.text) } }} />
        <p>Takes over everything from YGOPRODeck without questions. Your own changes stay. This cannot be undone.</p>
      </Dialog>
    </section>
  );
}

/** In all languages at once: the same card is often doubled in each. */
function DoubledCards({ languages }: { languages: readonly string[] }) {
  const client = useQueryClient();
  const { data } = useQuery({
    queryKey: ["app", "doubled", languages],
    queryFn: ({ signal }) => Promise.all(languages.map(async (language) => ({ language, items: (await take(api.GET("/api/v1/db/duplicates", { params: { query: { language } }, signal }))).items }))),
  });
  const doubled = data?.filter(({ items }) => items.length > 0);
  const count = doubled?.reduce((sum, { items }) => sum + items.length, 0) ?? 0;
  const merge = useChange({
    send: async (body: { languages: readonly string[] }, once) => {
      const done = [];
      for (const language of body.languages) {
        const { merged, merge_id: id } = await take(api.POST("/api/v1/db/duplicates/merge", { body: { language, dry_run: false }, headers: { "Idempotency-Key": `${once["Idempotency-Key"]}-${language}` } }));
        done.push({ merged, undo: id && `merge:${language}:${id}` });
      }
      return done;
    },
    refreshes: ["app"],
    onSaved: (output) => sayDone(client, output ? `${counted(output.reduce((sum, { merged }) => sum + (merged ?? 0), 0), "card")} merged` : "Merged", { undo_ids: output?.flatMap(({ undo }) => undo || []) ?? [] }),
  });
  return (
    <section aria-labelledby="by-hand-doubled">
      <h3 id="by-hand-doubled">Cards listed twice</h3>
      <NotSavedNote change={merge} />
      {doubled && (count === 0 ? <p className="small">None</p> : (
        <>
          <Button small busy={merge.busy} onClick={() => merge.run({ languages: doubled.map(({ language }) => language) })}>Merge {counted(count, "card")}</Button>
          <List label="Cards listed twice">
            {doubled.flatMap(({ language, items }) => items.map(({ card_id: id, copies, merged, printings_kept }) => (
              <Row key={`${language}-${id}`} title={merged.shown_name ?? merged.name ?? `Card ${id}`} detail={<BeforeAfter {...(languages.length > 1 && { label: LANGUAGES.of(language)! })} before={`listed ${copies.length} times`} after={`once, with ${counted(printings_kept, "printing")}`} />} />
            )))}
          </List>
        </>
      ))}
    </section>
  );
}

function LanguageSelect({ languages, value, onChange }: { languages: readonly string[]; value: string; onChange: (language: string) => void }) {
  return (
    <Select label="Language" value={value} onChange={({ target }) => onChange(target.value)}>
      {languages.map((language) => <option key={language} value={language}>{LANGUAGES.of(language)}</option>)}
    </Select>
  );
}
