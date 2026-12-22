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
import { PasteArea, PicturePreview } from "../../ui/PictureSource";
import { Segmented } from "../../ui/Segmented";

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

const KINDS = ".jpg,.jpeg,.png,.webp,.gif";
type From = "file" | "link" | "paste";
const FROM: { value: From; label: string }[] = [{ value: "file", label: "File" }, { value: "link", label: "Link" }, { value: "paste", label: "Paste" }];
const NO_LINK = "Enter a link that starts with https://";
const isLink = (text: string) => /^https?:\/\/\S+$/i.test(text.trim());

function PictureForm({ card, language, onClose, onAdded }: Props) {
  const [from, setFrom] = useState<From>("file");
  const [file, setFile] = useState<File>();
  const [link, setLink] = useState("");
  const [largeFile, setLargeFile] = useState<File>();
  const [largeLink, setLargeLink] = useState("");
  const [checked, setChecked] = useState(false);
  const add = useChange({
    send: (picture: Record<string, File | string | undefined>, once) => {
      const body = new FormData();
      for (const [name, value] of Object.entries(picture)) if (value) body.set(name, value);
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
  const has = from === "link" ? isLink(link) : file !== undefined;
  const isLargeWrong = !largeFile && largeLink.trim() !== "" && !isLink(largeLink);
  const submit = (event: FormEvent) => {
    event.preventDefault();
    setChecked(true);
    if (has && !isLargeWrong) add.run({ ...(from === "link" ? { link: link.trim() } : { file }), ...(largeFile ? { large_file: largeFile } : { large_link: largeLink.trim() }) });
  };
  return (
    <form className="catalog-form" onSubmit={submit} noValidate>
      <Segmented label="Where the picture comes from" value={from} onChange={(next) => { setFrom(next); setChecked(false); }} options={FROM} />
      {from === "file" && <FileDrop label="Choose a picture or drop it here" hint="JPEG, PNG, WebP or GIF, at most 15 MB" accept={KINDS} onFiles={([one]) => setFile(one)} />}
      {from === "link" && <TextField label="Link to the picture" type="url" inputMode="url" placeholder="https://" value={link} error={checked && !has ? NO_LINK : problemOf("link")} onChange={({ target }) => setLink(target.value)} />}
      {from === "paste" && <PasteArea onFile={setFile} />}
      {from !== "link" && file && <PicturePreview file={file} />}
      {from !== "link" && checked && !has && <p className="catalog-missing" role="alert">Choose a picture first.</p>}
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
