import "./merge.css";

import { useQueries, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";
import { useNavigate } from "react-router";

import { api, take } from "../../api/client";
import { ApiError, messageOf } from "../../api/errors";
import type { components } from "../../api/schema";
import { collectionQuery } from "../../data/catalog";
import { type Once, useChange } from "../../data/change";
import { collectionName, useOpenCollection } from "../../data/openCollection";
import { fold } from "../../data/text";
import { sayWithUndo } from "../../data/undo";
import { Button, ButtonLink } from "../../ui/Button";
import { Select, TextField } from "../../ui/Field";
import { counted } from "../../ui/Figures";
import { Loading } from "../../ui/Loading";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Note } from "../../ui/Note";
import { Empty, Page } from "../../ui/Page";
import { fieldsReady, useField } from "../../ui/useField";

type Schemas = components["schemas"];
type Request = Schemas["MergeRequest"];

/** Two collections become a new one. Both stay, so nothing can go wrong with them. */
export function Component() {
  const { files, file, error } = useOpenCollection();
  const client = useQueryClient();
  if (!files) {
    return (
      <Page title="Merge collections">
        {error ? <Empty icon="warning" title="The collections could not be loaded" action={<Button look="main" onClick={() => void client.refetchQueries({ queryKey: ["collections"] })}>Try again</Button>}>{messageOf(error)}</Empty> : <Loading lines={4} label="Loading the collections" />}
      </Page>
    );
  }
  if (files.length < 2) {
    return <Page title="Merge collections"><Empty icon="copies" title="There is only one collection" action={<ButtonLink look="main" to="/cards">To your cards</ButtonLink>}>Merging needs two.</Empty></Page>;
  }
  return <MergeForm files={files} start={file ?? files[0]!} />;
}

const sum = (collection: Schemas["CompactCollection"] | undefined): number | undefined => collection?.entries.quantity.reduce((all, one) => all + one, 0);

function MergeForm({ files, start }: { files: string[]; start: string }) {
  const client = useQueryClient();
  const navigate = useNavigate();
  const { choose } = useOpenCollection();
  const [wantedFirst, setFirst] = useState(start);
  const [wantedSecond, setSecond] = useState("");
  // Another device may have removed one meanwhile.
  const first = files.includes(wantedFirst) ? wantedFirst : "";
  const second = files.includes(wantedSecond) ? wantedSecond : "";
  const [sameStorage, setSameStorage] = useState<Request["same_storage"]>("rename");
  const [sameCopies, setSameCopies] = useState<Request["same_copies"]>("average");
  const name = useField("", (text) => (text.trim() === "" ? "Enter a name" : files.some((one) => fold(collectionName(one)) === fold(text)) ? "There is a collection with this name" : undefined));
  const [shown, setShown] = useState(false);
  const wrong = first === "" ? "Choose a collection" : undefined;
  const wrongSecond = second === "" ? "Choose a collection" : second === first ? "Choose another one than the first" : undefined;
  const loaded = useQueries({ queries: [first, second].map((one) => ({ ...collectionQuery(one), enabled: one !== "" })) });
  const [one, two] = [loaded[0]?.data, loaded[1]?.data];
  const [copiesOne, copiesTwo] = [sum(one), sum(two)];
  const same = one && two && !wrongSecond ? one.storages.filter((storage) => two.storages.some((other) => other.name === storage.name)).map((storage) => storage.name) : [];

  const change = useChange<Request, { made: Schemas["MergedCollection"]; revision: string | null }>({
    send: async (body, once) => {
      let revision: string | null = null;
      const made = await take(api.POST("/api/v1/collections/merge", { body, headers: once }).then((answer) => {
        revision = answer.response.headers.get("ETag");
        return answer;
      }));
      return { made, revision };
    },
    refreshes: ["collections"],
    onSaved: (saved) => {
      if (saved) {
        const { made, revision } = saved;
        const undo = (once: Once) => take(api.DELETE("/api/v1/collections/{filename}", { params: { path: { filename: made.file } }, headers: { ...once, ...(revision && { "If-Match": revision }) } }));
        sayWithUndo(client, `${collectionName(made.file)} made, ${counted(made.copies, "copy")}`, ["collections", "preferences"], undo);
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
    if (!fieldsReady(event.currentTarget, [check(wrong), check(wrongSecond), name])) return;
    change.run({ first, second, name: name.value.trim(), same_storage: sameStorage, same_copies: sameCopies });
  };
  const options = <><option value="" disabled>Choose</option>{files.map((each) => <option key={each} value={each}>{collectionName(each)}</option>)}</>;
  return (
    <Page title="Merge collections" intro="They become a new collection. Both of them stay as they are.">
      <form className="cards-merge" onSubmit={submit} noValidate>
        <Select label="First collection" value={first} error={shown ? wrong : undefined} hint={copiesOne === undefined ? undefined : counted(copiesOne, "copy")} onChange={(event) => setFirst(event.target.value)}>{options}</Select>
        <Select label="Second collection" value={second} error={shown ? wrongSecond : undefined} hint={copiesTwo === undefined ? undefined : counted(copiesTwo, "copy")} onChange={(event) => setSecond(event.target.value)}>{options}</Select>
        <TextField label="Name of the new collection" autoComplete="off" {...name.props} error={name.props.error ?? taken} />
        <Select label="Storages with the same name" value={sameStorage} hint={same.length > 0 ? `In both: ${same.join(", ")}` : undefined} onChange={(event) => setSameStorage(event.target.value as Request["same_storage"])}>
          <option value="rename">Keep both, the second one gets a new name</option>
          <option value="first">One storage, described as in the first</option>
          <option value="second">One storage, described as in the second</option>
        </Select>
        <Select label="Equal copies bought at two prices" value={sameCopies} onChange={(event) => setSameCopies(event.target.value as Request["same_copies"])}>
          <option value="average">Average price, the total stays right</option>
          <option value="first">Price of the first collection</option>
        </Select>
        {loaded.some(({ error }) => error) && <Note kind="warn">A collection could not be loaded, so its numbers are missing here. It can still be merged.</Note>}
        {!wrongSecond && copiesOne !== undefined && copiesTwo !== undefined && <p role="status"><b>{counted(copiesOne + copiesTwo, "copy")}</b> together</p>}
        <NotSavedNote change={change} />
        <div className="cards-merge-actions">
          <ButtonLink to="/cards">Cancel</ButtonLink>
          <Button look="main" type="submit" busy={change.busy}>Merge</Button>
        </div>
      </form>
    </Page>
  );
}
