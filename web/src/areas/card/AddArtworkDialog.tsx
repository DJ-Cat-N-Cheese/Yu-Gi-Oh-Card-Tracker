import { useQuery } from "@tanstack/react-query";
import { type ClipboardEvent, type FormEvent, useEffect, useMemo, useState } from "react";

import { api, take } from "../../api/client";
import { ApiError } from "../../api/errors";
import { useChange } from "../../data/change";
import { groupOf, type Library } from "../../data/library";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { CheckBox, Select, TextField } from "../../ui/Field";
import { FileDrop } from "../../ui/FileDrop";
import { Fold } from "../../ui/Fold";
import { Loading } from "../../ui/Loading";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { say } from "../../ui/say";
import { Segmented } from "../../ui/Segmented";
import { fullCardQuery, printingWords, type Schemas, variantOf } from "./queries";

const KINDS = "image/jpeg,image/png,image/webp,image/gif";
type From = "file" | "link" | "paste";

/** A picture the catalog does not have, for a printing of this card. */
export function AddArtworkDialog({ open, onClose, ...rest }: { open: boolean; onClose: () => void; library: Library; card: number; printing: number }) {
  return (
    <Dialog open={open} onClose={onClose} title="Add artwork">
      <ArtworkForm {...rest} onClose={onClose} />
    </Dialog>
  );
}

interface Artwork {
  variant: string;
  file: File | undefined;
  link: string;
  largeFile: File | undefined;
  largeLink: string;
  replace: boolean;
}

function ArtworkForm({ card, onClose, ...now }: { library: Library; card: number; printing: number; onClose: () => void }) {
  const [{ library, printing }] = useState(now); // positions in a newer library can be other printings
  const id = library.cards.id[card]!;
  const full = useQuery(fullCardQuery(id));
  const [from, setFrom] = useState<From>("file");
  const [file, setFile] = useState<File>();
  const [link, setLink] = useState("");
  const [largeFile, setLargeFile] = useState<File>();
  const [largeLink, setLargeLink] = useState("");
  const [chosen, setChosen] = useState(printing);
  const [replace, setReplace] = useState(false);
  const [missing, setMissing] = useState(false);
  const change = useChange<Artwork, Schemas["ArtworkAdded"]>({
    send: (artwork, once) => {
      const body = new FormData();
      body.set("variant_id", artwork.variant);
      if (artwork.file) body.set("file", artwork.file);
      else body.set("link", artwork.link);
      if (artwork.largeFile) body.set("large_file", artwork.largeFile);
      else if (artwork.largeLink) body.set("large_link", artwork.largeLink);
      if (artwork.replace) body.set("replace", "true");
      return take(api.POST("/api/v1/db/cards/{card_id}/artworks", { params: { path: { card_id: id } }, body: body as never, headers: once }));
    },
    refreshes: ["app", "images"],
    onSaved: () => {
      say("Artwork added");
      onClose();
    },
  });
  if (!full.data) return <Loading lines={3} label="Loading the printings" />;
  const known = [...groupOf(library.printingsOfCard, card)].filter((one) => variantOf(library, one, full.data) !== undefined);
  const variant = variantOf(library, chosen, full.data) ?? (known[0] === undefined ? undefined : variantOf(library, known[0], full.data));
  if (variant === undefined) return <p>The catalog has no printing of this card that an artwork could belong to.</p>;
  const { error } = change.problem ?? {};
  const field = error instanceof ApiError ? error.field : undefined;
  const has = from === "link" ? /^https?:\/\/\S+$/i.test(link.trim()) : file !== undefined;
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (!has) return setMissing(true);
    change.run({ variant, file: from === "link" ? undefined : file, link: link.trim(), largeFile, largeLink: largeLink.trim(), replace });
  };
  const take1 = (files: File[]) => {
    setFile(files[0]);
    setMissing(false);
  };
  return (
    <form onSubmit={submit}>
      <Segmented label="Where the picture comes from" value={from} onChange={(next) => { setFrom(next); setMissing(false); }} options={[{ value: "file", label: "File" }, { value: "link", label: "Link" }, { value: "paste", label: "Paste" }]} />
      {from === "file" && <FileDrop label="Choose a picture or drop it here" hint="JPEG, PNG, WebP or GIF, at most 15 MB" accept={KINDS} onFiles={take1} />}
      {from === "link" && (
        <TextField label="Link to the picture" type="url" inputMode="url" placeholder="https://" value={link} error={missing && !has ? "Enter a link that starts with https://" : field === "link" ? (error as ApiError).message : undefined} onChange={(event) => setLink(event.target.value)} />
      )}
      {from === "paste" && <PasteArea onFile={(pasted) => take1([pasted])} />}
      {missing && !has && from !== "link" && <p className="card-missing" role="alert">Choose a picture first.</p>}
      {from !== "link" && file && <Preview file={file} name={library.cards.name[card]!} />}
      <Select label="Belongs to printing" value={chosen} onChange={(event) => setChosen(Number(event.target.value))}>
        {known.map((one) => <option key={one} value={one}>{printingWords(library, one)}</option>)}
      </Select>
      <CheckBox label="Use it instead of the present picture of this printing" checked={replace} onChange={(event) => setReplace(event.target.checked)} />
      <Fold title="Another file for the large view">
        <div className="card-part">
          <FileDrop label={largeFile?.name ?? "Choose a picture or drop it here"} accept={KINDS} onFiles={(files) => setLargeFile(files[0])} />
          <TextField label="Or a link" type="url" value={largeLink} onChange={(event) => setLargeLink(event.target.value)} error={field === "large_link" ? (error as ApiError).message : undefined} />
        </div>
      </Fold>
      <NotSavedNote change={change} />
      <div className="actions">
        <Button onClick={onClose}>Cancel</Button>
        <Button look="main" type="submit" busy={change.busy}>Add artwork</Button>
      </div>
    </form>
  );
}

function PasteArea({ onFile }: { onFile: (file: File) => void }) {
  const [wrong, setWrong] = useState(false);
  const paste = (event: ClipboardEvent) => {
    event.preventDefault();
    const file = [...event.clipboardData.files].find((one) => one.type.startsWith("image/"));
    setWrong(!file);
    if (file) onFile(file);
  };
  return <TextField label="Copy a picture, then paste it here" value="" onChange={() => undefined} onPaste={paste} error={wrong ? "There is no picture in what was pasted. Copy the picture itself, not its page." : undefined} />;
}

function Preview({ file, name }: { file: File; name: string }) {
  const address = useMemo(() => URL.createObjectURL(file), [file]);
  const [size, setSize] = useState<{ width: number; height: number }>();
  useEffect(() => () => URL.revokeObjectURL(address), [address]);
  return (
    <div className="card-preview">
      <img src={address} alt={`New artwork of ${name}`} onLoad={({ currentTarget: { naturalWidth: width, naturalHeight: height } }) => setSize({ width, height })} />
      <div>
        {size && <b>{size.width} × {size.height} pixels</b>}
        <p className="small">Used for tiles and for the large view.</p>
      </div>
    </div>
  );
}
