import { type FormEvent, useState } from "react";

import { api, take } from "../../api/client";
import { useChange } from "../../data/change";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { Select } from "../../ui/Field";
import { FileDrop } from "../../ui/FileDrop";
import { NotSavedNote } from "../../ui/NotSavedNote";
import type { Printing } from "./answer";

interface MissingArtworkProps {
  card: number;
  /** Those a picture can belong to. */
  printings: readonly Printing[];
  busy: boolean;
  onAdded: (printing: Printing) => void;
}

/** The artwork of this card is not in the catalog: a picture adds it, for this card and for every later scan. */
export function MissingArtwork({ printings, ...rest }: MissingArtworkProps) {
  const [open, setOpen] = useState(false);
  const [now, setNow] = useState(printings);
  const known = printings.filter(({ variant_id: variant, source }) => variant !== null && source === "catalog");
  if (known.length === 0) return null;
  const start = () => {
    setNow(known.filter((one, at) => known.findIndex(({ set_code: code, rarity }) => code === one.set_code && rarity === one.rarity) === at));
    setOpen(true);
  };
  return (
    <>
      <Button look="quiet" aria-haspopup="dialog" onClick={start}>Missing artwork</Button>
      <Dialog open={open} onClose={() => setOpen(false)} title="Add the missing artwork"><PictureForm {...rest} printings={now} onClose={() => setOpen(false)} /></Dialog>
    </>
  );
}

function PictureForm({ card, printings, busy, onAdded, onClose }: MissingArtworkProps & { onClose: () => void }) {
  const [chosen, setChosen] = useState(printings.length === 1 ? printings[0]!.id : "");
  const [file, setFile] = useState<File>();
  const [tried, setTried] = useState(false);
  const printing = printings.find(({ id }) => id === chosen);
  const add = useChange({
    send: ({ picture, to }: { picture: File; to: Printing }, once) => {
      const body = new FormData();
      body.set("variant_id", to.variant_id!);
      body.set("file", picture);
      return take(api.POST("/api/v1/db/cards/{card_id}/artworks", { params: { path: { card_id: card } }, body: body as never, headers: once }));
    },
    refreshes: ["app", "images", "review", "scan"],
    onSaved: (saved, { to }) => {
      onClose();
      if (saved) onAdded({ ...to, id: "", image_id: saved.picture_id, variant_id: saved.variant_id ?? null });
    },
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    setTried(true);
    if (file && printing) add.run({ picture: file, to: printing });
  };
  return (
    <form className="review-hand" onSubmit={submit}>
      {printings.length > 1 && (
        <Select label="Printing" value={chosen} error={tried && !printing ? "Choose the printing" : undefined} onChange={({ target }) => setChosen(target.value)}>
          <option value="" disabled>Choose</option>
          {printings.map(({ id, set_code: code, rarity }) => <option key={id} value={id}>{code}, {rarity}</option>)}
        </Select>
      )}
      <FileDrop label={file?.name ?? "Choose a picture of the card"} hint={tried && !file ? "A picture is needed" : "JPEG, PNG, WebP or GIF"} accept=".jpg,.jpeg,.png,.webp,.gif" onFiles={([one]) => setFile(one)} />
      <NotSavedNote change={add} />
      <Button look="main" type="submit" busy={add.busy || busy}>Use for this card</Button>
    </form>
  );
}
