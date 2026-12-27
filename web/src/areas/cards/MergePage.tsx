import "./merge.css";

import { type QueryClient, queryOptions, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";
import { useNavigate } from "react-router";

import { api, take } from "../../api/client";
import { ApiError, messageOf } from "../../api/errors";
import type { components } from "../../api/schema";
import { collectionQuery } from "../../data/catalog";
import { type Once, useChange } from "../../data/change";
import { collectionDeleted, deletingHere, deletionFailed, nameProblem } from "../../data/collectionNames";
import { collectionName, useOpenCollection } from "../../data/openCollection";
import { refresh } from "../../data/refresh";
import { fileNow } from "../../data/renames";
import { failedText, newKey, Tries } from "../../data/tries";
import { sayIfSlow, sayWithUndo } from "../../data/undo";
import { Button, ButtonLink } from "../../ui/Button";
import { Select, TextField } from "../../ui/Field";
import { counted } from "../../ui/Figures";
import { Loading } from "../../ui/Loading";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Note } from "../../ui/Note";
import { Empty, Page } from "../../ui/Page";
import { List, Row } from "../../ui/Row";
import { say } from "../../ui/say";
import { fieldsReady, useField } from "../../ui/useField";

type Schemas = components["schemas"];
type Request = Schemas["MergeRequest"];

/** Two collections become a new one. Both stay, so nothing can go wrong with them. */
export function Component() {
  const { files, file, error } = useOpenCollection();
  const client = useQueryClient();
  if (!files || file === undefined) { // as long as nobody knows which one is open, none may stand in the form
    return (
      <Page title="Merge collections">
        {error ? <Empty icon="warning" title="The collections could not be loaded" action={<Button look="main" onClick={() => void client.refetchQueries({ queryKey: ["collections"] })}>Try again</Button>}>{messageOf(error)}</Empty> : <Loading lines={4} label="Loading the collections" />}
      </Page>
    );
  }
  if (files.length < 2) {
    return <Page title="Merge collections"><Empty icon="copies" title="There is only one collection" action={<ButtonLink look="main" to="/cards">To your cards</ButtonLink>}>Merging needs two.</Empty></Page>;
  }
  return <MergeForm files={files} start={file ?? ""} />;
}

const deleting = new Set<string>();
/** Their scans and purchases follow the copies. */
function deleteOld(client: QueryClient, id: string, names: string): void {
  if (deleting.has(id)) return; // pressed twice
  const params = { path: { merge_id: id } };
  const tries = new Tries<string>();
  let attempt = tries.attempt(id, undefined); // with the same key for every try
  const run = async () => {
    deleting.add(id);
    const stopSaying = sayIfSlow(`Deleting ${names}`);
    try {
      await take(api.POST("/api/v1/collections/merges/{merge_id}/delete-sources", { params, headers: { "Idempotency-Key": attempt.key } }));
      sayWithUndo(client, `Deleted ${names}`, AFTER, (once) => take(api.POST("/api/v1/collections/merges/{merge_id}/restore-sources", { params, headers: once })));
    } catch (error) {
      const refused = error instanceof ApiError && error.code === "conflict";
      const { saved, look, text } = tries.failed(attempt, error);
      // The server deletes what is still there, so asking anew does nothing twice either.
      if (look) attempt = { ...attempt, key: newKey() };
      say(saved === "unknown" && !look ? text : saved === "unknown" ? "It is not known yet whether they were deleted. Trying again is safe." : failedText(error, "Not deleted"), { bad: true, ...(!refused && { action: { label: "Try again", run: () => void run() } }) });
    } finally {
      deleting.delete(id);
      stopSaying();
      void refresh(client, AFTER);
    }
  };
  void run();
}
/** Those that are missing because the server was stopped while it deleted them or brought them back. */
async function bringBack(client: QueryClient, id: string, names: string): Promise<void> {
  if (deleting.has(id)) return;
  deleting.add(id);
  const stopSaying = sayIfSlow(`Bringing back ${names}`);
  try {
    await take(api.POST("/api/v1/collections/merges/{merge_id}/restore-sources", { params: { path: { merge_id: id } }, headers: { "Idempotency-Key": newKey() } }));
    say(`Brought back ${names}`);
  } catch (error) {
    say(failedText(error, "Not brought back"), { bad: true }); // the list says what is there, and the button is still in it
  } finally {
    deleting.delete(id);
    stopSaying();
    void refresh(client, AFTER);
  }
}

const changedWarning = (changed: string[]) => `${changed.map(collectionName).join(" and ")} changed since the merge. Look at it, then delete it from the menu of the collection.`;

/** Earlier merges whose old collections are still there, so their copies count twice. */
function Earlier() {
  const client = useQueryClient();
  const { data } = useQuery(mergesQuery);
  // A new merge from another device must not put its Delete button where a finger is aimed.
  // Keep the order first shown on this visit, but use the latest names and actions.
  const [rows, setRows] = useState<ReadonlyMap<string, Schemas["OpenMerge"]>>(new Map());
  if (!data || data.merges.length === 0) return null;
  const live = new Map(data.merges.map((merge) => [merge.merge_id, merge]));
  // A deletion can briefly report a changed source before the merge disappears.
  // Reserve the original Delete row in both states. A longer explanation goes
  // after the list so it cannot move another Delete under a finger.
  const changedRows = data.merges.filter(({ merge_id, changed, back }) => {
    const before = rows.get(merge_id);
    return changed.length && !back.length && before && !before.changed.length && !before.back.length;
  });
  const blocked = new Set(changedRows.map((merge) => merge.merge_id));
  const updates = data.merges.filter((merge) => !blocked.has(merge.merge_id) && rows.get(merge.merge_id) !== merge);
  if (updates.length) setRows(new Map([...rows, ...updates.map((merge) => [merge.merge_id, merge] as const)]));
  return (
    <section className="cards-merged">
      <h2>Merged, and the old ones still count</h2>
      <List label="Earlier merges">
        {[...rows.values()].map(({ merge_id: id, file, left, back, changed }) => {
          const names = left.map(collectionName).join(" and ");
          const missing = back.map(collectionName).join(" and ");
          const there = `${names} ${left.length === 1 ? "is" : "are"} still there`;
          const what = left.length === 1 ? "Delete the old one" : "Delete the two old ones";
          const unavailable = !live.has(id) ? "No longer listed" : blocked.has(id) ? "Source changed" : undefined;
          const detail = changed.length > 0 ? changedWarning(changed) : left.length === 0 ? `${missing} can be brought back` : missing ? `${there}, ${missing} is missing` : there;
          return (
            <Row
              key={id}
              title={collectionName(file)}
              detail={unavailable ? <span className="cards-merge-gone"><span aria-hidden="true">{detail}</span><span>{unavailable}</span></span> : detail}
              actions={
                <>
                  {missing && <Button small disabled={!!unavailable} aria-label={`Bring back the old collections: ${missing}`} onClick={() => void bringBack(client, id, missing)}>Bring back the old collections</Button>}
                  {changed.length === 0 && left.length > 0 && <Button small disabled={!!unavailable} aria-label={`${what}: ${names}, merged into ${collectionName(file)}`} onClick={() => deleteOld(client, id, names)}>{what}</Button>}
                </>
              }
            />
          );
        })}
      </List>
      {changedRows.map(({ merge_id, file, changed }) => <Note key={merge_id} kind="warn"><b>{collectionName(file)}</b> · {changedWarning(changed)}</Note>)}
    </section>
  );
}
const mergesQuery = queryOptions({ queryKey: ["collections", "merges"], queryFn: ({ signal }) => take(api.GET("/api/v1/collections/merges", { signal })) });

const AFTER = ["collections", "images", "purchases"] as const;

const sum = (collection: Schemas["CompactCollection"] | undefined): number | undefined => collection?.entries.quantity.reduce((all, one) => all + one, 0);

function MergeForm({ files, start }: { files: string[]; start: string }) {
  const client = useQueryClient();
  const navigate = useNavigate();
  const { choose, countFrom, from } = useOpenCollection();
  const [wantedFirst, setFirst] = useState(start);
  const [wantedSecond, setSecond] = useState("");
  // Another device may have removed one meanwhile.
  const first = files.includes(wantedFirst) ? wantedFirst : "";
  const second = files.includes(wantedSecond) ? wantedSecond : "";
  const [sameStorage, setSameStorage] = useState<Request["same_storage"]>("rename");
  const [sameCopies, setSameCopies] = useState<Request["same_copies"]>("average");
  const name = useField("", (text) => nameProblem(text, files));
  const [shown, setShown] = useState(false);
  const wrong = first === "" ? "Choose a collection" : undefined;
  const wrongSecond = second === "" ? "Choose a collection" : second === first ? "Choose another one than the first" : undefined;
  const loaded = useQueries({ queries: [first, second].map((one) => ({ ...collectionQuery(one), enabled: one !== "" })) });
  const [one, two] = [loaded[0]?.data, loaded[1]?.data];
  const [copiesOne, copiesTwo] = [sum(one), sum(two)];
  // The lines are there from the start, so that nothing moves when the numbers come.
  const counting = loaded.some(({ isLoading }) => isLoading);
  // The selected file can disappear just before the collection list catches up.
  // Keep the hint in its line rather than adding a warning above the deletion buttons.
  const gone = loaded.map(({ error }, at) => error instanceof ApiError && error.status === 404 ||
    (at === 0 ? wantedFirst !== first : wantedSecond !== second));
  const copiesOf = (at: 0 | 1) => gone[at] ? "No longer available" : loaded[at]?.isLoading ? "Counting the copies" : loaded[at]?.data && counted(sum(loaded[at].data)!, "copy");
  const same = one && two && !wrongSecond ? one.storages.filter((storage) => two.storages.some((other) => other.name === storage.name)).map((storage) => storage.name) : [];

  // The list of common storages can span several lines. Reserve those exact lines
  // until the user chooses again, without showing or announcing outdated names.
  const lostPair = wantedFirst && wantedSecond && wantedFirst !== wantedSecond && gone.some(Boolean);
  const storageHint = wrongSecond ? undefined : same.length > 0 ? `In both: ${same.join(", ")}` : counting ? "Looking for them" : "There are none";
  const [lastHint, setLastHint] = useState(storageHint);
  if (!lostPair && lastHint !== storageHint) setLastHint(storageHint);

  const change = useChange<Request, Schemas["MergedCollection"]>({
    send: (body, once) => take(api.POST("/api/v1/collections/merge", { body, headers: once })),
    refreshes: ["collections"],
    onSaved: (made, input) => {
      if (made) {
        const params = { path: { merge_id: made.merge_id } };
        const names = `${collectionName(input.first)} and ${collectionName(input.second)}`;
        const undo = async (headers: Once) => {
          const wasOpen = deletingHere(fileNow(made.file));
          try {
            await take(api.POST("/api/v1/collections/merges/{merge_id}/undo", { params, headers }));
          } catch (error) {
            deletionFailed(client, fileNow(made.file), wasOpen);
            throw error;
          }
          const next = collectionDeleted(client, fileNow(made.file), wasOpen, true);
          if (wasOpen && from !== "open") countFrom(from);
          else if (next) now = ` You are now in '${collectionName(next)}'.`;
        };
        let now = "";
        const merged = `${names} merged into ${collectionName(made.file)}`;
        sayWithUndo(client, `${collectionName(made.file)} made, ${counted(made.copies, "copy")}. ${names} are still there and count as well.`, ["collections"], undo, { label: "Delete the two old ones", run: () => deleteOld(client, made.merge_id, names) }, () => (now ? `${merged}.${now}` : merged));
        choose(made.file);
      }
      void navigate("/cards");
    },
  });
  const refused = change.problem?.error instanceof ApiError ? change.problem.error : undefined;
  const taken = refused?.field === "name" ? refused.message : undefined;
  const check = (problem: string | undefined) => ({ problem, show: () => setShown(true) });
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    // The answer to the first try is not known, so this asks again for the same. The name would seem to be taken, by itself.
    if (change.problem?.saved === "unknown" && !change.problem.look) return change.again();
    if (!fieldsReady(event.currentTarget, [check(wrong), check(wrongSecond), name])) return;
    change.run({ first, second, name: name.value.trim(), same_storage: sameStorage, same_copies: sameCopies });
  };
  const options = <><option value="" disabled>Choose</option>{files.map((each) => <option key={each} value={each}>{collectionName(each)}</option>)}</>;
  return (
    <Page title="Merge collections" intro="They become a new collection. Both of them stay as they are.">
      <form className="cards-merge" onSubmit={submit} noValidate>
        <Select label="First collection" value={first} error={shown ? wrong : undefined} hint={copiesOf(0)} onChange={(event) => setFirst(event.target.value)}>{options}</Select>
        <Select label="Second collection" value={second} error={shown ? wrongSecond : undefined} hint={copiesOf(1)} onChange={(event) => setSecond(event.target.value)}>{options}</Select>
        <TextField label="Name of the new collection" autoComplete="off" {...name.props} error={name.props.error ?? taken} />
        <Select label="Storages with the same name" value={sameStorage} hint={lostPair ? <span className="cards-merge-unavailable" aria-hidden="true">{lastHint}</span> : storageHint} onChange={(event) => setSameStorage(event.target.value as Request["same_storage"])}>
          <option value="rename">Keep both, the second one gets a new name</option>
          <option value="first">One storage, described as in the first</option>
          <option value="second">One storage, described as in the second</option>
        </Select>
        <Select label="Equal copies bought at two prices" value={sameCopies} onChange={(event) => setSameCopies(event.target.value as Request["same_copies"])}>
          <option value="average">Average price, the total stays right</option>
          <option value="first">Price of the first collection</option>
        </Select>
        {loaded.some(({ error }, at) => error && !gone[at]) && <Note kind="warn">A collection could not be loaded, so its numbers are missing here. It can still be merged.</Note>}
        {lostPair ? <p role="status">Choose two collections</p> : !wrongSecond && (counting || (copiesOne !== undefined && copiesTwo !== undefined)) && <p role="status">{counting ? "Counting the copies" : <><b>{counted(copiesOne! + copiesTwo!, "copy")}</b> together</>}</p>}
        <NotSavedNote change={change} />
        <div className="cards-merge-actions">
          <ButtonLink to="/cards">Cancel</ButtonLink>
          <Button look="main" type="submit" busy={change.busy}>Merge</Button>
        </div>
      </form>
      <Earlier />
    </Page>
  );
}
