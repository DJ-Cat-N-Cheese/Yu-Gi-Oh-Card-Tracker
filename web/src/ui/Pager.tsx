import "./Stepper.css";

import { useState } from "react";

import { IconButton } from "./Button";

/** Pages of a binder or a long list. The number can be typed. Not shown for a single page. */
export function Pager({ label, page, pages, onChange }: { label: string; page: number; pages: number; onChange: (page: number) => void }) {
  const [typed, setTyped] = useState<string>();
  if (pages <= 1) return null;
  const commit = () => {
    if (typed === undefined) return;
    setTyped(undefined);
    if (/^\d+$/.test(typed.trim())) onChange(Math.min(pages, Math.max(1, Number(typed))));
  };
  return (
    <nav className="pager" aria-label={label}>
      <IconButton icon="back" label="Previous page" disabled={page <= 1} onClick={() => onChange(page - 1)} />
      <span>Page</span>
      <input
        className="stepper-input"
        inputMode="numeric"
        autoComplete="off"
        aria-label={`Page, 1 to ${pages}`}
        value={typed ?? page}
        onFocus={(event) => event.target.select()}
        onChange={(event) => setTyped(event.target.value)}
        onBlur={commit}
        onKeyDown={(event) => event.key === "Enter" && commit()}
      />
      <span>of {pages}</span>
      <IconButton icon="forward" label="Next page" disabled={page >= pages} onClick={() => onChange(page + 1)} />
    </nav>
  );
}
