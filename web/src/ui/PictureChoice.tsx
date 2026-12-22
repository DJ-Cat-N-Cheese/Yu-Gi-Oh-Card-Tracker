import { useState } from "react";

import { TextField } from "./Field";
import { FileDrop } from "./FileDrop";
import { PasteArea, PicturePreview } from "./PictureSource";
import { Segmented } from "./Segmented";

export const PICTURE_KINDS = ".jpg,.jpeg,.png,.webp,.gif";
export const NO_LINK = "Enter a link that starts with https://";
export const isLink = (text: string) => /^https?:\/\/\S+$/i.test(text.trim());

export interface ChosenPicture {
  file?: File;
  link?: string;
}
type From = "file" | "link" | "paste";
const FROM: { value: From; label: string }[] = [{ value: "file", label: "File" }, { value: "link", label: "Link" }, { value: "paste", label: "Paste" }];

interface Props {
  /** Nothing if there is none yet, or the link is not one. */
  onChange: (picture: ChosenPicture | undefined) => void;
  /** Somebody wanted to go on, so what is missing is said. */
  checked: boolean;
  onFrom: () => void;
  linkProblem?: string | undefined;
}

/** A picture from a file, a link or the clipboard. */
export function PictureChoice({ onChange, checked, onFrom, linkProblem }: Props) {
  const [from, setFrom] = useState<From>("file");
  const [file, setFile] = useState<File>();
  const [link, setLink] = useState("");
  const tell = (where: From, one: File | undefined, text: string) => onChange(where === "link" ? (isLink(text) ? { link: text.trim() } : undefined) : one && { file: one });
  const take = (one: File | undefined) => {
    setFile(one);
    tell(from, one, link);
  };
  return (
    <>
      <Segmented label="Where the picture comes from" value={from} onChange={(next) => { setFrom(next); onFrom(); tell(next, file, link); }} options={FROM} />
      {from === "file" && <FileDrop label="Choose a picture or drop it here" hint="JPEG, PNG, WebP or GIF, at most 15 MB" accept={PICTURE_KINDS} onFiles={([one]) => take(one)} />}
      {from === "link" && <TextField label="Link to the picture" type="url" inputMode="url" placeholder="https://" value={link} error={checked && !isLink(link) ? NO_LINK : linkProblem} onChange={({ target }) => { setLink(target.value); tell(from, file, target.value); }} />}
      {from === "paste" && <PasteArea onFile={take} />}
      {from !== "link" && file && <PicturePreview file={file} />}
      {from !== "link" && checked && !file && <p className="picture-missing" role="alert">Choose a picture first.</p>}
    </>
  );
}
