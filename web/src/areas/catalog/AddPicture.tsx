import { type FormEvent, useState } from "react";

import { api, take } from "../../api/client";
import { ApiError } from "../../api/errors";
import { useChange } from "../../data/change";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { TextField } from "../../ui/Field";
import { FileDrop } from "../../ui/FileDrop";
import { Fold } from "../../ui/Fold";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { type ChosenPicture, isLink, NO_LINK, PICTURE_KINDS as KINDS, PictureChoice } from "../../ui/PictureChoice";

interface Props {
  card: number;
  language: string;
  onClose: () => void;
  /** The picture is there; a printing gets it with Save. */
  onAdded: (image: number) => void;
}

/** A picture that the catalog does not have. */
export function AddPicture({ open, ...rest }: Props & { open: boolean }) {
  return <Dialog open={open} onClose={rest.onClose} title="Add artwork"><PictureForm {...rest} /></Dialog>;
}

function PictureForm({ card, language, onClose, onAdded }: Props) {
  const [picture, setPicture] = useState<ChosenPicture>();
  const [largeFile, setLargeFile] = useState<File>();
  const [largeLink, setLargeLink] = useState("");
  const [checked, setChecked] = useState(false);
  const add = useChange({
    send: (sent: Record<string, File | string | undefined>, once) => {
      const body = new FormData();
      for (const [name, value] of Object.entries(sent)) if (value) body.set(name, value);
      return take(api.POST("/api/v1/db/cards/{card_id}/pictures", { params: { path: { card_id: card }, query: { language } }, body: body as never, headers: once }));
    },
    refreshes: [],
    onSaved: (saved) => {
      if (saved) onAdded(saved.image_id);
      onClose();
    },
  });
  const { error } = add.problem ?? {};
  const problemOf = (field: string) => (error instanceof ApiError && error.field === field ? error.message : undefined);
  const isLargeWrong = !largeFile && largeLink.trim() !== "" && !isLink(largeLink);
  const submit = (event: FormEvent) => {
    event.preventDefault();
    setChecked(true);
    if (picture && !isLargeWrong) add.run({ ...picture, ...(largeFile ? { large_file: largeFile } : { large_link: largeLink.trim() }) });
  };
  return (
    <form className="catalog-form" onSubmit={submit} noValidate>
      <PictureChoice onChange={setPicture} checked={checked} onFrom={() => setChecked(false)} linkProblem={problemOf("link")} />
      <Fold title="Another file for the large view">
        <div className="catalog-form">
          <FileDrop label={largeFile?.name ?? "Choose a picture or drop it here"} accept={KINDS} onFiles={([one]) => setLargeFile(one)} />
          {!largeFile && <TextField label="Or a link" type="url" inputMode="url" placeholder="https://" value={largeLink} error={checked && isLargeWrong ? NO_LINK : problemOf("large_link")} onChange={({ target }) => setLargeLink(target.value)} />}
        </div>
      </Fold>
      <NotSavedNote change={add} />
      <div className="actions">
        <Button onClick={onClose}>Cancel</Button>
        <Button look="main" type="submit" busy={add.busy}>Add artwork</Button>
      </div>
    </form>
  );
}
