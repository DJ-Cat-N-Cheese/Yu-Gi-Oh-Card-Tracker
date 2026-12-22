import { type FormEvent, useState } from "react";

import { api, take } from "../../api/client";
import { ApiError } from "../../api/errors";
import { useChange } from "../../data/change";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { TextField } from "../../ui/Field";
import { FileDrop } from "../../ui/FileDrop";
import { NotSavedNote } from "../../ui/NotSavedNote";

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
  const [link, setLink] = useState("");
  const [missing, setMissing] = useState(false);
  const add = useChange({
    send: ({ file, address }: { file?: File; address?: string }, once) => {
      const body = new FormData();
      if (file) body.set("file", file);
      else body.set("link", address!);
      return take(api.POST("/api/v1/db/cards/{card_id}/pictures", { params: { path: { card_id: card }, query: { language } }, body: body as never, headers: once }));
    },
    refreshes: [],
    onSaved: (saved) => {
      if (saved) onAdded(saved.image_id);
      onClose();
    },
  });
  const { error } = add.problem ?? {};
  const isLink = /^https?:\/\/\S+$/i.test(link.trim());
  const submit = (event: FormEvent) => {
    event.preventDefault();
    setMissing(!isLink);
    if (isLink) add.run({ address: link.trim() });
  };
  return (
    <form className="catalog-form" onSubmit={submit}>
      <FileDrop label={add.busy ? "One moment" : "Choose a picture or drop it here"} hint="JPEG, PNG, WebP or GIF, at most 15 MB" accept=".jpg,.jpeg,.png,.webp,.gif" onFiles={([file]) => file && add.run({ file })} />
      <TextField label="Or a link" type="url" inputMode="url" placeholder="https://" value={link} error={missing && !isLink ? "Enter a link that starts with https://" : error instanceof ApiError && error.field === "link" ? error.message : undefined} onChange={({ target }) => setLink(target.value)} />
      <NotSavedNote change={add} />
      <div className="actions">
        <Button onClick={onClose}>Cancel</Button>
        <Button look="main" type="submit" busy={add.busy}>Load</Button>
      </div>
    </form>
  );
}
