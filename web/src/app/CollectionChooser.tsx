import { useEffect, useEffectEvent, useState } from "react";

import { type CollectionTask, collectionWindows as windows } from "../areas/cards";
import { collectionName, goneText, type OwnedFrom, useCollectionGone, useOpenCollection } from "../data/openCollection";
import { Waiting } from "../ui/Dialog";
import { MenuButton, type MenuEntry } from "../ui/Menu";
import { say } from "../ui/say";
import { useAddress } from "../ui/useAddress";

/** The pages that only count or show copies, and what they can count from besides the open collection. */
const COUNTS_FROM: Record<string, Exclude<OwnedFrom, "open">[]> = { "/": ["all"], "/cards": ["all"], "/sets": ["all", "none"], "/decks": ["all", "none"] };
/** Where a phone has the chooser too. On other pages the collection makes no difference, or is asked there. */
const ON_PHONE = new Set(["/", "/cards", "/decks", "/storage", "/sealed", "/sets"]);
const WORDS = { all: "All collections", none: "No collection" };

/** `?open=Main.json` in an address opens that collection. Links from outside and old bookmarks have it. */
function useCollectionInAddress(files: string[] | undefined, choose: (file: string) => void) {
  const [params, setParams] = useAddress();
  const wanted = params.get("open");
  const open = useEffectEvent((file: string) => {
    if (files?.includes(file)) choose(file);
    setParams((old) => { old.delete("open"); return old; }, { replace: true });
  });
  const known = files !== undefined;
  useEffect(() => {
    if (wanted !== null && known) open(wanted);
  }, [wanted, known]);
}

/** Which collection is open, for every page. */
export function CollectionChooser({ path }: { path: string }) {
  const { file, files, from, choose, countFrom } = useOpenCollection();
  useCollectionInAddress(files, choose);
  // Keep the choices in place while the menu is open. If one goes away, disable it immediately.
  const [held, setHeld] = useState<{ file: string | null; choices: string[] }>();
  const choices = held && held.file === file ? held.choices : files;
  const [task, setTask] = useState<CollectionTask>();
  const { module: parts, failed } = windows.useWindows(task !== undefined);
  // The page of one set counts like the list of sets.
  const others = (COUNTS_FROM[`/${path.split("/")[1]}`] ?? []).filter((one) => one !== "all" || (choices?.length ?? 0) > 1);
  const isCard = path.startsWith("/cards/"); // its copies can be changed, so it is about one collection
  const now = !isCard && from !== "open" && others.includes(from) ? from : "open";
  useCollectionGone((gone, next, isDeleted) => say(goneText(gone, now === "open" ? next : undefined, isDeleted ? undefined : "is not there any more")));
  if (file === undefined || !files || !choices) return null;
  const close = () => setTask(undefined);
  const name = now === "open" ? (file ? collectionName(file) : "No collection yet") : WORDS[now];
  const available = new Set(files);
  const entries: MenuEntry[] = choices.map((other) => ({
    label: collectionName(other),
    disabled: !available.has(other),
    checked: now === "open" && other === file,
    onSelect: () => {
      if (other !== file || from !== "open") choose(other);
    },
  }));
  if (others.length > 0 && !isCard) {
    entries.push("line", ...others.map((one) => ({
      label: WORDS[one],
      disabled: one === "all" && files.length < 2,
      ...(one === "none" && { hint: "Nothing counts as owned" }),
      checked: now === one,
      onSelect: () => countFrom(one),
    })));
  }
  if (choices.length > 0) entries.push("line");
  entries.push({ label: "New collection", icon: "plus", onSelect: () => setTask("new") });
  if (file && now === "open") {
    entries.push(
      { label: "Rename", icon: "edit", onSelect: () => setTask("rename") },
      { label: "Export", icon: "download", onSelect: () => setTask("export") },
      { label: "Delete", icon: "trash", danger: true, onSelect: () => setTask("delete") },
    );
  }
  entries.push({ label: "Deleted collections", icon: "undo", onSelect: () => setTask("deleted") });
  if (choices.length > 1) entries.push("line", { label: "Merge collections", disabled: files.length < 2, icon: "copies", to: "/collections/merge" });
  return (
    <div className={path === "/cards" || (files.length > 1 && ON_PHONE.has(path)) ? "chooser chooser--phone" : "chooser"}>
      <MenuButton key={file} label={`Collection: ${name}`} entries={entries} onOpenChange={(open) => setHeld(open ? { file, choices: files } : undefined)}>
        <span className="chooser-name">{name}</span>
      </MenuButton>
      {task && (parts ? <parts.CollectionWindow task={task} file={file} onClose={close} /> : <Waiting title="Collection" failed={failed} onClose={close} />)}
    </div>
  );
}
