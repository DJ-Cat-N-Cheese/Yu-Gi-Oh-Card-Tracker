import "./PictureSource.css";

import { type ClipboardEvent, useEffect, useMemo, useState } from "react";

import { TextField } from "./Field";

/** Takes a picture from the clipboard. */
export function PasteArea({ onFile }: { onFile: (file: File) => void }) {
  const [wrong, setWrong] = useState(false);
  const paste = (event: ClipboardEvent) => {
    event.preventDefault();
    const file = [...event.clipboardData.files].find((one) => one.type.startsWith("image/"));
    setWrong(!file);
    if (file) onFile(file);
  };
  return <TextField label="Copy a picture, then paste it here" value="" onChange={() => undefined} onPaste={paste} error={wrong ? "There is no picture in what was pasted. Copy the picture itself, not its page." : undefined} />;
}

/** The chosen picture and its size, before it is sent. */
export function PicturePreview({ file }: { file: File }) {
  const address = useMemo(() => URL.createObjectURL(file), [file]);
  const [size, setSize] = useState<string>();
  useEffect(() => () => URL.revokeObjectURL(address), [address]);
  return (
    <div className="picture-preview">
      <img src={address} alt="The chosen artwork" onLoad={({ currentTarget: { naturalWidth, naturalHeight } }) => setSize(`${naturalWidth} × ${naturalHeight} pixels`)} />
      {size && <b>{size}</b>}
    </div>
  );
}
