import "./FileDrop.css";

import { type ReactNode, useState } from "react";

import { Icon } from "./Icon";

interface FileDropProps {
  label: string;
  hint?: ReactNode;
  /** As for a file field: `.csv,.json`. Files that are dropped are checked as well. */
  accept: string;
  multiple?: boolean;
  onFiles: (files: File[]) => void;
}

/** Choose files, or drop them here. */
export function FileDrop({ label, hint, accept, multiple = false, onFiles }: FileDropProps) {
  const [over, setOver] = useState(false);
  const [refused, setRefused] = useState<string>();
  const take = (files: File[]) => {
    const endings = accept.split(",").map((ending) => ending.trim().toLowerCase());
    const good = files.filter((file) => endings.some((ending) => file.name.toLowerCase().endsWith(ending)));
    const bad = files.find((file) => !good.includes(file));
    setRefused(bad && `${bad.name} is not a ${endings.join(" or ")} file.`);
    if (good.length > 0) onFiles(multiple ? good : good.slice(0, 1));
  };
  return (
    <div>
      {/* oxlint-disable-next-line jsx-a11y/no-noninteractive-element-interactions -- dropping is an extra; the field inside does the same */}
      <label
        className={over ? "file file--over" : "file"}
        onDragOver={(event) => {
          event.preventDefault();
          setOver(true);
        }}
        onDragLeave={() => setOver(false)}
        onDrop={(event) => {
          event.preventDefault();
          setOver(false);
          take([...event.dataTransfer.files]);
        }}
      >
        <Icon name="file" />
        <b>{label}</b>
        {hint && <small>{hint}</small>}
        <input
          type="file"
          accept={accept}
          multiple={multiple}
          onChange={(event) => {
            take([...(event.target.files ?? [])]);
            event.target.value = ""; // the same file can be chosen again
          }}
        />
      </label>
      <p className="field-error" role="alert">{refused}</p>
    </div>
  );
}
