import "./lab.css";

import { queryOptions, useQuery, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useMemo, useState } from "react";

import { api, take } from "../../api/client";
import { messageOf } from "../../api/errors";
import type { components } from "../../api/schema";
import { useLibrary } from "../../data/catalog";
import { useChange } from "../../data/change";
import { isRunning, type Job, jobsQuery } from "../../data/jobs";
import { useLive } from "../../data/live";
import { reload } from "../../data/refresh";
import { labQuery } from "../../data/scan";
import { Button } from "../../ui/Button";
import { Combobox } from "../../ui/Combobox";
import { TextField } from "../../ui/Field";
import { FileDrop } from "../../ui/FileDrop";
import { Fold } from "../../ui/Fold";
import { JobStatus } from "../../ui/JobStatus";
import { Loading, LoadingRows } from "../../ui/Loading";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Page } from "../../ui/Page";
import { List, Row } from "../../ui/Row";
import { say } from "../../ui/say";
import { Segmented } from "../../ui/Segmented";
import { Camera } from "./Camera";

type Schemas = components["schemas"];
const ROTATIONS = ["0", "90", "180", "270"] as const;
type Rotation = (typeof ROTATIONS)[number];
const NO_FILES: string[] = [];
const PICTURE_KINDS = ".jpg,.jpeg,.png,.webp";
/** The crops of one line of print: as wide as a column they would be a few pixels high. */
const STRIPS = new Set(["Set code", "Edition"]);
const TEXTS: Record<string, string> = { set_code: "Set code", name: "Name", passcode: "Passcode", raw: "Everything" };

function formOf(file: File): never {
  const form = new FormData();
  form.append("file", file);
  return form as never;
}

/** What the scanner sees, and how often it is right. For developers. */
export function Component() {
  const client = useQueryClient();
  const { data: lab, error, refetch } = useQuery(labQuery);
  // The results of the benchmark and of "Read again" are not part of their jobs, so they are loaded when these have ended.
  useLive("jobs", ({ data }) => {
    const job = data as Job;
    if (["scan_lab", "scan_pictures"].includes(job.kind) && !isRunning(job)) void reload(client, { queryKey: labQuery.queryKey, exact: true });
  });
  let content: ReactNode;
  if (error && !lab) content = <Note kind="bad" action={<Button small onClick={() => void refetch()}>Try again</Button>}>{messageOf(error)}</Note>;
  else if (!lab) content = <LoadingRows label="Loading the scan lab" />;
  else if (!lab.available) content = <Note kind="warn">{lab.message}</Note>;
  else {
    content = (
      <div className="lab">
        <Photo canKeep={lab.camera} />
        <div>
          <Benchmark lab={lab} />
          <References lab={lab} />
          <LiveScanner />
        </div>
      </div>
    );
  }
  return <Page title="Scan lab">{content}</Page>;
}

let photos = 0;

/** `taken`: during a recording, which then keeps it. */
interface Photograph {
  id: number;
  file: File;
  taken?: { recording: string; browser_ms: number } | undefined;
}

function Photo({ canKeep }: { canKeep: boolean }) {
  const [photo, setPhoto] = useState<Photograph>();
  const [rotation, setRotation] = useState<Rotation>("0");
  const { data, error, refetch, isFetching } = useQuery({
    queryKey: ["content", "lab", photo?.id, rotation], // the same picture is always seen the same way
    queryFn: ({ signal }) => take(api.POST("/api/v1/scan/lab/analyse", { params: { query: { rotation: Number(rotation), ...photo!.taken } }, body: formOf(photo!.file), signal })),
    enabled: photo !== undefined,
    staleTime: Infinity,
    gcTime: 0, // pictures are large
    retry: false,
  });
  return (
    <div>
      <section aria-label="Picture">
        <FileDrop label={photo ? "Choose another picture" : "Choose a picture"} hint={photo?.file.name} accept={PICTURE_KINDS} onFiles={([file]) => file && setPhoto({ id: ++photos, file })} />
        <Camera canKeep={canKeep} rotation={Number(rotation)} onPicture={(file, taken) => setPhoto({ id: ++photos, file, taken })} />
        <Segmented label="Rotation" value={rotation} options={ROTATIONS.map((value) => ({ value, label: `${value}°` }))} onChange={setRotation} />
      </section>
      {isFetching ? <Loading label="Looking at the picture" /> : error ? <Note kind="bad" action={<Button small onClick={() => void refetch()}>Try again</Button>}>{messageOf(error)}</Note> : data && <Analysis found={data} />}
      {photo && <Label key={photo.id} file={photo.file} rotation={Number(rotation)} found={data?.card_id ?? null} />}
    </div>
  );
}

const milliseconds = (ms: number | null | undefined): string | undefined => (ms === null || ms === undefined ? undefined : `${Math.round(ms).toLocaleString("en-US")} ms`);

function Analysis({ found }: { found: Schemas["LabAnalysis"] }) {
  return (
    <>
      <section aria-labelledby="lab-result">
        <h2 id="lab-result">Result</h2>
        <Note kind={found.sure ? "good" : "warn"}>
          <b>{found.name ?? "No card"}</b>{found.set_code && `, ${found.set_code}`}, {found.sure ? "sure" : (found.reason ?? "not sure").replaceAll("_", " ")}, {milliseconds(found.total_ms)}
          {!found.card_found && ", no card edges found"}
        </Note>
        <div className="lab-pictures">
          {found.pictures.map(({ title, image }) => <figure key={title} className={STRIPS.has(title) ? "lab-strip" : undefined}><img src={image} alt="" /><figcaption className="small">{title}</figcaption></figure>)}
        </div>
      </section>
      <section aria-labelledby="lab-text">
        <h2 id="lab-text">Text read</h2>
        <dl className="lab-facts">
          {Object.entries(found.text).map(([key, value]) => <Fact key={key} name={TEXTS[key] ?? key}>{value || "none"}</Fact>)}
          {found.readings.map(({ kind, read, status, value, options }, index) => (
            <Fact key={index} name={`Looks like (${kind.replaceAll("_", " ")})`}>{[`${read}${value && value !== read ? ` is ${value}` : ""}`, status, options.length > 1 && options.join(" or ")].filter(Boolean).join(", ")}</Fact>
          ))}
        </dl>
      </section>
      <section aria-labelledby="lab-methods">
        <h2 id="lab-methods">Methods</h2>
        {found.methods.map(({ method, top, confident, ms, detail }) => (
          <Fold key={method} open title={[method, confident ? "sure" : undefined, milliseconds(ms)].filter(Boolean).join(", ")}>
            {detail && <p className="small">{detail}</p>}
            {top.length > 0 ? <Hits label={method} hits={top} /> : !detail && <p className="small">Nothing</p>}
          </Fold>
        ))}
      </section>
      {found.readers.length > 0 && <Readers readers={found.readers} />}
    </>
  );
}

const READERS: Record<string, string> = { accurate: "Accurate", fast: "Fast", doctr: "docTR" };
/** Everything each text reader saw, in the order in which it stands on the card. */
function Readers({ readers }: { readers: readonly Schemas["LabReader"][] }) {
  return (
    <section aria-labelledby="lab-readers">
      <h2 id="lab-readers">Text readers</h2>
      {readers.map(({ reader, ms, error, lines }) => (
        <Fold key={reader} open title={[READERS[reader] ?? reader, milliseconds(ms)].filter(Boolean).join(", ")}>
          {error ? <p className="small">{error}</p> : lines.length === 0 ? <p className="small">Nothing</p> : (
            <List label={READERS[reader] ?? reader}>
              {lines.map(({ text, confidence }, index) => <Row key={`${index} ${text}`} title={text} figure={typeof confidence === "number" ? share(confidence) : undefined} />)}
            </List>
          )}
        </Fold>
      ))}
    </section>
  );
}

const share = (part: number): string => `${Math.round(part * 100)}%`;
const Fact = ({ name, children }: { name: string; children: ReactNode }) => <><dt>{name}</dt><dd>{children}</dd></>;

function Hits({ label, hits }: { label: string; hits: readonly Schemas["LabHit"][] }) {
  return <List label={label}>{hits.map(({ card_id, name, score }) => <Row key={card_id} title={name} detail={String(card_id)} figure={score === null || score === undefined ? undefined : score.toFixed(2)} />)}</List>;
}

/** Keeps the picture with the right answer, for the benchmark. */
function Label({ file, rotation, found }: { file: File; rotation: number; found: number | null }) {
  const { library } = useLibrary(NO_FILES);
  const [chosen, setChosen] = useState<string | null>();
  const [kept, setKept] = useState(false);
  const keep = useChange({
    send: (input: { file: File; rotation: number; card: number }, once) =>
      take(api.POST("/api/v1/scan/lab/labels", { params: { query: { card_id: input.card, rotation: input.rotation } }, body: formOf(input.file), headers: once })),
    refreshes: ["scan"],
    onSaved: () => {
      setKept(true);
      say("Picture kept");
    },
  });
  const options = useMemo(() => library?.cards.name.map((name, card) => ({ value: String(library.cards.id[card]), label: name })) ?? [], [library]);
  const card = chosen === undefined ? (found === null ? null : String(found)) : chosen;
  return (
    <section aria-labelledby="lab-label">
      <h2 id="lab-label">Right answer</h2>
      <Combobox label="Card" placeholder="Choose a card" options={options} value={card} onChange={setChosen} />
      <NotSavedNote change={keep} />
      <div className="lab-line"><Button busy={keep.busy} disabled={card === null || kept} onClick={() => keep.run({ file, rotation, card: Number(card) })}>{kept ? "Kept" : "Keep picture"}</Button></div>
    </section>
  );
}

function Benchmark({ lab: { labelled, benchmark } }: { lab: Schemas["LabState"] }) {
  const [rotation, setRotation] = useState<Rotation>("0");
  const job = useQuery(jobsQuery).data?.jobs.find(({ kind }) => kind === "scan_lab");
  const isBusy = job !== undefined && isRunning(job);
  const start = useChange({
    send: (body: { rotation: number }, once) => take(api.POST("/api/v1/scan/lab/benchmark", { body, headers: once })),
    refreshes: ["jobs"],
  });
  return (
    <section aria-labelledby="lab-benchmark">
      <h2 id="lab-benchmark">Benchmark</h2>
      <p className="small">{labelled.toLocaleString("en-US")} {labelled === 1 ? "picture" : "pictures"} with the right answer</p>
      <Segmented label="Rotation of the benchmark" value={rotation} options={ROTATIONS.map((value) => ({ value, label: `${value}°` }))} onChange={setRotation} />
      <NotSavedNote change={start} />
      <div className="lab-line"><Button busy={isBusy || start.busy} disabled={labelled === 0} onClick={() => start.run({ rotation: Number(rotation) })}>Run</Button></div>
      {job && <JobStatus job={job} />}
      {benchmark && !isBusy && <Results benchmark={benchmark} />}
    </section>
  );
}

function Results({ benchmark: { frames, first, first_five, confident, confident_right, median_ms, failures, file } }: { benchmark: Schemas["LabBenchmark"] }) {
  return (
    <>
      <dl className="lab-facts">
        <Fact name="Pictures">{frames}</Fact>
        <Fact name="Right">{share(first)}</Fact>
        <Fact name="In the first five">{share(first_five)}</Fact>
        <Fact name="Sure">{confident}{confident_right !== null && confident_right !== undefined && `, ${share(confident_right)} right`}</Fact>
        <Fact name="Time">{milliseconds(median_ms) ?? "unknown"}</Fact>
      </dl>
      {failures.length > 0 && (
        <Fold title={`Wrong or not sure (${failures.length})`}>
          <p className="small">All of them: {file}</p>
          <List label="Wrong or not sure">
            {failures.map(({ file: name, expected, found, reason }) => (
              <Row key={name} title={expected.name} detail={[name, found.length > 0 && `found ${found.map((hit) => hit.name).join(", ")}`, reason?.replaceAll("_", " ")].filter(Boolean).join("; ")} />
            ))}
          </List>
        </Fold>
      )}
    </>
  );
}

const DECISIONS_POLL_MS = 3_000;
const scannerQuery = queryOptions({
  queryKey: ["scan", "lab", "scanner"],
  queryFn: ({ signal }) => take(api.GET("/api/v1/scan/lab/scanner", { signal })),
  refetchInterval: DECISIONS_POLL_MS,
});

/** What the scan page did with the last pictures of its camera, and the limits it works with. */
function LiveScanner() {
  const { data, error, refetch } = useQuery(scannerQuery);
  if (error && !data) return <Note kind="bad" action={<Button small onClick={() => void refetch()}>Try again</Button>}>{messageOf(error)}</Note>;
  if (!data) return <LoadingRows label="Loading the last camera pictures" />;
  return (
    <>
      <section aria-labelledby="lab-decisions">
        <h2 id="lab-decisions">Last camera pictures</h2>
        {data.decisions.length === 0 ? <p className="small">None since the app started</p> : (
          <List label="Last camera pictures">
            {data.decisions.map(({ at, used, reason, card, measured }, index) => (
              <Row
                key={`${at} ${index}`}
                title={card ?? (used ? "Used" : "Not used")}
                detail={[new Date(at).toLocaleTimeString("en-US"), card && (used ? "used" : "not used"), reason?.replaceAll("_", " "), ...Object.entries(measured).map(([name, value]) => `${name} ${value}`)].filter(Boolean).join(", ")}
              />
            ))}
          </List>
        )}
      </section>
      <Fold title="Log">
        {data.log.length === 0 ? <p className="small">Nothing since the app started</p> : (
          <ol className="lab-log" aria-label="Log">
            {data.log.map(({ at, text, bad }, index) => <li key={`${at} ${index}`} className={bad ? "lab-log-bad" : undefined}><time>{new Date(at).toLocaleTimeString("en-US")}</time> {text}</li>)}
          </ol>
        )}
      </Fold>
      {data.limits.length > 0 && (
        <section aria-labelledby="lab-limits">
          <h2 id="lab-limits">Limits</h2>
          <p className="small">For all scans until the app restarts</p>
          {data.limits.map((limit) => <LimitField key={`${limit.name} ${limit.value}`} limit={limit} />)}
        </section>
      )}
    </>
  );
}

function LimitField({ limit: { name, label, low, high, step, value, default: usual } }: { limit: Schemas["LabLimit"] }) {
  const [typed, setTyped] = useState(String(value));
  const change = useChange({
    send: (next: number | null, once) => take(api.PUT("/api/v1/scan/lab/limits/{name}", { params: { path: { name } }, body: { value: next }, headers: once })),
    refreshes: ["scan"],
  });
  const wanted = Number(typed);
  const isValid = typed.trim() !== "" && wanted >= low && wanted <= high && Number.isInteger(Math.round((wanted / step) * 1000) / 1000);
  return (
    <form
      noValidate
      onSubmit={(event) => {
        event.preventDefault();
        if (isValid && wanted !== value) change.run(wanted);
      }}
    >
      <div className="lab-line">
        <TextField label={label} hint={`${low} to ${high}, usually ${usual}`} type="number" inputMode="decimal" min={low} max={high} step={step} value={typed} onChange={({ target }) => setTyped(target.value)} error={isValid ? undefined : `Enter ${low} to ${high}, in steps of ${step}`} />
        <Button type="submit" small busy={change.busy} disabled={!isValid || wanted === value}>Set</Button>
        {value !== usual && <Button small busy={change.busy} onClick={() => change.run(null)}>Reset</Button>}
      </div>
      <NotSavedNote change={change} />
    </form>
  );
}

function References({ lab: { references, building, cards, cards_without_picture: without, unusable = [], unusable_pictures: damaged } }: { lab: Schemas["LabState"] }) {
  const job = useQuery(jobsQuery).data?.jobs.find(({ kind }) => kind === "scan_pictures");
  const isBusy = job ? isRunning(job) : building;
  const again = useChange({ send: (_: null, once) => take(api.POST("/api/v1/scan/lab/index", { headers: once })), refreshes: ["scan", "jobs"] });
  return (
    <section aria-labelledby="lab-references">
      <h2 id="lab-references">Card pictures to compare with</h2>
      <p className="small">{(references ?? 0).toLocaleString("en-US")}</p>
      {without > 0 && <Note>{without.toLocaleString("en-US")} of {cards.toLocaleString("en-US")} cards have no picture here. The scanner can find them only by their text.</Note>}
      <NotSavedNote change={again} />
      <div className="lab-line"><Button busy={again.busy || isBusy} disabled={!references} onClick={() => again.run(null)}>Read again</Button></div>
      {job && <JobStatus job={job} />}
      {!isBusy && damaged === 0 && <Note kind="good">The scanner can use all of them.</Note>}
      {!isBusy && !!damaged && (
        <Fold title={`Damaged or empty (${damaged.toLocaleString("en-US")})`}>
          <List label="Damaged or empty">{unusable.map(({ card_id, name }) => <Row key={card_id} title={name} detail={`${card_id}.jpg`} />)}</List>
        </Fold>
      )}
    </section>
  );
}
