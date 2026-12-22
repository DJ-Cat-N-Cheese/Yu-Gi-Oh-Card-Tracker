import { useEffect, useState } from "react";

import { IconButton } from "../ui/Button";
import { Dialog } from "../ui/Dialog";
import { SearchInput } from "../ui/Field";
import { Icon } from "../ui/Icon";
import { loadLater } from "../ui/loadLater";
import { Note } from "../ui/Note";

/** Fetched when somebody reaches for the search; a finger or the mouse is there a moment before the click. */
const { start: loadQuickSearch, useLater: useQuickSearch } = loadLater(() => import("./QuickSearchList"));

const PLACEHOLDER = "Find a card, set or page";
const ahead = () => void loadQuickSearch();
const isMac = /Mac|iPhone|iPad/.test(navigator.userAgent);

/** Finds a card, a set or a page from everywhere, also with ⌘K or Ctrl K. */
export function QuickSearch({ look }: { look: "field" | "icon" }) {
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
  const { module, failed } = useQuickSearch(open);
  const show = () => {
    setText("");
    setOpen(true);
  };

  useEffect(() => {
    if (look !== "field") return; // one of the two looks listens
    const onKey = (event: KeyboardEvent) => {
      if (event.key.toLowerCase() !== "k" || !(event.metaKey || event.ctrlKey) || event.altKey || event.shiftKey) return;
      if (document.querySelector("dialog:modal")) return; // signing in again
      event.preventDefault(); // the browser's own search field
      setText("");
      setOpen(true);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [look]);

  return (
    <>
      {look === "field" ? (
        <button type="button" className="input input--search quick" aria-haspopup="dialog" onClick={show} onPointerEnter={ahead} onFocus={ahead}>
          <Icon name="search" />
          <span>{PLACEHOLDER}</span>
          <kbd>{isMac ? "⌘K" : "Ctrl K"}</kbd>
        </button>
      ) : (
        <IconButton icon="search" label="Search" aria-haspopup="dialog" onClick={show} onPointerEnter={ahead} onFocus={ahead} />
      )}
      <Dialog open={open} onClose={() => setOpen(false)} title="Search" bare>
        {module ? <module.QuickSearchList label={PLACEHOLDER} text={text} onText={setText} onDone={() => setOpen(false)} />
          : failed ? <Note kind="bad">The search could not be loaded. Reload the page.</Note>
            : <SearchInput label={PLACEHOLDER} value={text} onChange={setText} />}
      </Dialog>
    </>
  );
}
