import { useEffect, useEffectEvent } from "react";
import { useSearchParams } from "react-router";

import { collectionName, type OwnedFrom, useOpenCollection } from "../data/openCollection";
import { MenuButton, type MenuEntry } from "../ui/Menu";

/** The pages that only count or show copies, and what they can count from besides the open collection. */
const COUNTS_FROM: Record<string, Exclude<OwnedFrom, "open">[]> = { "/": ["all"], "/cards": ["all"], "/sets": ["all", "none"], "/decks": ["all", "none"] };
/** Where a phone has the chooser too. On other pages the collection makes no difference, or is asked there. */
const ON_PHONE = new Set(["/", "/cards", "/decks", "/storage", "/sealed", "/sets"]);
const WORDS = { all: "All collections", none: "No collection" };

/** `?open=Main.json` in an address opens that collection. Links from outside and old bookmarks have it. */
function useCollectionInAddress(files: string[] | undefined, choose: (file: string) => void) {
  const [params, setParams] = useSearchParams();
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
  if (!file || !files) return null;
  // The page of one set counts like the list of sets.
  const others = (COUNTS_FROM[`/${path.split("/")[1]}`] ?? []).filter((one) => one !== "all" || files.length > 1);
  const isCard = path.startsWith("/cards/"); // its copies can be changed, so it is about one collection
  const now = !isCard && from !== "open" && others.includes(from) ? from : "open";
  const name = now === "open" ? collectionName(file) : WORDS[now];
  const entries: MenuEntry[] = files.map((other) => ({
    label: collectionName(other),
    checked: now === "open" && other === file,
    onSelect: () => {
      if (other !== file || from !== "open") choose(other);
    },
  }));
  if (others.length > 0 && !isCard) {
    entries.push("line", ...others.map((one) => ({
      label: WORDS[one],
      ...(one === "none" && { hint: "Nothing counts as owned" }),
      checked: now === one,
      onSelect: () => countFrom(one),
    })));
  }
  if (files.length > 1) entries.push("line", { label: "Merge collections", icon: "copies", to: "/collections/merge" });
  return (
    <div className={files.length > 1 && ON_PHONE.has(path) ? "chooser chooser--phone" : "chooser"}>
      <MenuButton label={`Collection: ${name}`} entries={entries}>
        <span className="chooser-name">{name}</span>
      </MenuButton>
    </div>
  );
}
