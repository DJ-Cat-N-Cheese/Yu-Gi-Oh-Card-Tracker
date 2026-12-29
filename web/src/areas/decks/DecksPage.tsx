import "./decks.css";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useDeferredValue, useEffect, useEffectEvent, useMemo, useRef, useState } from "react";

import { api, take } from "../../api/client";
import { messageOf } from "../../api/errors";
import { useChange } from "../../data/change";
import { useUndoEntry } from "../../data/lastUndo";
import { sayDone } from "../../data/undo";
import { useOwnedLibrary } from "../../data/openLibrary";
import { Button } from "../../ui/Button";
import { Chip, Chips } from "../../ui/Chip";
import { CheckBox, SearchInput } from "../../ui/Field";
import { Icon } from "../../ui/Icon";
import { KeptList } from "../../ui/keptPlaces";
import { Link } from "../../ui/Link";
import { LoadingRows } from "../../ui/Loading";
import { MenuButton, type MenuEntry } from "../../ui/Menu";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Empty, Page } from "../../ui/Page";
import { say } from "../../ui/say";
import { Segmented } from "../../ui/Segmented";
import { SelectionBar } from "../../ui/SelectionBar";
import { useAddress } from "../../ui/useAddress";
import { useAddressText } from "../../ui/useAddressText";
import { useArrived } from "../../ui/useArrived";
import { useDeckChoices, useLastDeck } from "./choices";
import { deckAddress, playAddress, deckName, decksCounted, decksQuery, folderName, foldersQuery, type Listed, noteLists, oneOf, otherFolders, type Place, sayDeleted } from "./data";
import { DetailsDialog, ExportDialog, failedText, MoveDecksDialog, NewDeckDialog, RenameDeckDialog } from "./DeckDialogs";
import { DeckRow, STAR } from "./DeckRow";
import { allTags, type DeckFilter, type DeckItem, flatFolders, folderColor, type FolderNode, NO_FOLDER, selectDecks, type Sort, SORTS } from "./deckList";
import { Proposals } from "./Proposals";
import { DeleteFolderDialog, FolderDialog, useDeleteFolder } from "./FolderDialogs";

type Open =
  | { what: "new"; from: "empty" | "file" | "link" }
  | { what: "rename" | "details" | "export"; deck: DeckItem }
  | { what: "move"; decks: readonly Place[] }
  | { what: "folder"; folder?: FolderNode; parent?: string }
  | { what: "delete-folder"; folder: FolderNode };

/** What the list shows is in the address, so reload, back and a shared link show the same. */
function useDeckFilter() {
  const [params, setParams] = useAddress();
  const look = params.get("look");
  const [typed, setTyped] = useAddressText();
  const text = useDeferredValue(typed);
  const filter = useMemo<DeckFilter>(() => {
    const folder = params.get("in");
    const sort = params.get("sort") ?? "";
    return {
      text,
      view: folder !== null ? { folder } : params.has("favourites") ? "favorites" : "all",
      inside: params.get("inside") !== "no",
      tags: params.getAll("tag"),
      sort: Object.hasOwn(SORTS, sort) ? (sort as Sort) : "favorites",
    };
  }, [params, text]);
  const put = (change: (next: URLSearchParams) => void) =>
    setParams((before) => {
      const next = new URLSearchParams(before);
      change(next);
      return next;
    }, { replace: true, preventScrollReset: true });
  return {
    filter,
    typed,
    tiles: look === "tiles",
    setLook: (next: "tiles" | "list") => put((address) => address.set("look", next)),
    search: setTyped,
    showAll: () => {
      setTyped("");
      setParams((before) => new URLSearchParams([...before].filter(([name]) => name === "look" || name === "sort")), { replace: true, preventScrollReset: true });
    },
    setSort: (next: Sort) => put((address) => address.set("sort", next)),
    setInside: (inside: boolean) => put((address) => (inside ? address.delete("inside") : address.set("inside", "no"))),
    show: (view: DeckFilter["view"]) =>
      put((address) => {
        address.delete("in");
        address.delete("favourites");
        if (view === "favorites") address.set("favourites", "");
        else if (view !== "all") address.set("in", view.folder);
      }),
    setTags: (tags: readonly string[]) =>
      put((address) => {
        address.delete("tag");
        tags.forEach((tag) => address.append("tag", tag));
      }),
  };
}

export function Component() {
  const client = useQueryClient();
  const { library } = useOwnedLibrary();
  const { from, banlist, ready } = useDeckChoices();
  const { data: decks, error, refetch } = useQuery({ ...decksQuery(from, banlist), enabled: ready });
  const { data: tree, isFetching: isTreeLoading, isPending: noFolders } = useQuery(foldersQuery);
  const arrived = useArrived(noFolders);
  const { filter, typed, tiles, showAll, setLook, search, setSort, setInside, show, setTags } = useDeckFilter();
  const [open, setOpen] = useState<Open>();
  const [chosen, setChosen] = useState<ReadonlySet<string>>();
  const undo = useUndoEntry();
  const lastDeck = useLastDeck(decks ?? []);
  const close = () => setOpen(undefined);

  const favorite = useChange({
    send: ({ folder, filename, on }: Place & { on: boolean }, once) =>
      take(api.PATCH("/api/v1/decks/{filename}/metadata", { params: { path: { filename }, query: { folder } }, body: { favorite: on }, headers: once })),
    refreshes: ["decks"],
    onSaved: (deck, { filename, on }) => sayDone(client, `${deckName(filename)} ${on ? "is a favourite" : "is no longer a favourite"}`, deck),
  });
  const duplicate = useChange({
    send: ({ folder, filename }: Place, once) => take(api.POST("/api/v1/decks/{filename}/duplicate", { params: { path: { filename }, query: { folder } }, body: {}, headers: once })),
    refreshes: ["decks"],
    onSaved: (made) => sayDone(client, made ? `${deckName(made.filename)} created` : "Duplicated", made),
  });
  const listed = useRef<Listed>(new Map());
  const remove = useChange({
    send: (places: readonly Place[], once) => {
      noteLists(client, listed.current);
      return take(api.POST("/api/v1/decks/bulk-delete", { body: { decks: places.map(({ folder, filename }) => ({ folder, filename })) }, headers: once }));
    },
    refreshes: ["decks"],
    onSaved: (result, places) => {
      setChosen(undefined);
      const done = result?.done ?? places;
      if (result && result.errors.length > 0) say(failedText(result.errors, "deleted"), { bad: true });
      if (done.length > 0) sayDeleted(client, `${done.length === 1 ? deckName(done[0]!.filename) : decksCounted(done.length)} deleted`, oneOf(done), result?.undo_id, listed.current);
    },
  });

  const viewed = typeof filter.view === "object" ? filter.view.folder : undefined;
  const showFolder = useEffectEvent((folder: string) => show({ folder }));
  useEffect(() => {
    if (viewed === undefined || isTreeLoading || !tree) return;
    if (flatFolders(tree).some(({ path }) => path === viewed)) return otherFolders.seen(viewed);
    const other = otherFolders.insteadOf(viewed);
    if (other !== undefined) showFolder(other); // its new name was undone, or given again
  }, [viewed, isTreeLoading, tree]);

  const emptyFolder = useDeleteFolder(() => show("all"));

  const shown = useMemo(() => {
    const nameOf = (id: number) => {
      const card = library?.cardOf.get(id);
      return card === undefined ? undefined : library!.cards.name[card];
    };
    return selectDecks(decks ?? [], filter, nameOf);
  }, [decks, library, filter]);

  if (error && !decks) {
    return (
      <Page title="Decks">
        <Empty icon="warning" title="Your decks could not be loaded" action={<Button look="main" onClick={() => void refetch()}>Try again</Button>}>Nothing is lost. {messageOf(error)}</Empty>
      </Page>
    );
  }
  if (!decks || !arrived) return <Page title="Decks"><LoadingRows label="Loading your decks" /></Page>;

  const folders = flatFolders(tree ?? []).filter(({ path }) => path !== NO_FOLDER);
  const current = typeof filter.view === "object" ? folders.find(({ path }) => path === (filter.view as { folder: string }).folder) : undefined;
  const here = typeof filter.view === "object" ? filter.view.folder : NO_FOLDER;
  const loose = decks.filter(({ folder }) => folder === NO_FOLDER).length;
  const favorites = decks.filter((deck) => deck.favorite).length;
  const problem = tree?.[0]?.problem;
  const marked = chosen && shown.filter((deck) => chosen.has(deck.key));
  const tick = (key: string, on: boolean) =>
    setChosen((before) => {
      const next = new Set(before);
      if (on) next.add(key);
      else next.delete(key);
      return next;
    });

  const entries = (deck: DeckItem): MenuEntry[] => [
    { label: "Open", icon: "edit", to: deckAddress(deck) },
    { label: "Playtest", icon: "play", to: playAddress(deck) },
    { label: "Tags, cover, notes", icon: "tag", onSelect: () => setOpen({ what: "details", deck }) },
    { label: "Rename", icon: "edit", onSelect: () => setOpen({ what: "rename", deck }) },
    { label: "Duplicate", icon: "copies", onSelect: () => duplicate.run(deck) },
    { label: "Move to folder", icon: "forward", onSelect: () => setOpen({ what: "move", decks: [deck] }) },
    { label: "Export", icon: "download", onSelect: () => setOpen({ what: "export", deck }) },
    "line",
    { label: "Delete", icon: "trash", danger: true, onSelect: () => remove.run([deck]) },
  ];
  const removeFolder = (folder: FolderNode) => (folder.total_count === 0 ? emptyFolder.remove.run({ folder, mode: "move_to_main" }) : setOpen({ what: "delete-folder", folder }));
  const filtered = filter.text !== "" || filter.view !== "all" || filter.tags.length > 0;

  return (
    <Page
      title="Decks"
      intro={decksCounted(decks.length)}
      actions={
        <>
          <span className="decks-import"><Button onClick={() => setOpen({ what: "new", from: "file" })}>Import</Button></span>
          <Button look="main" onClick={() => setOpen({ what: "new", from: "empty" })}><Icon name="plus" />New deck</Button>
        </>
      }
    >
      {problem && <Note kind="warn">{problem}</Note>}
      {error && <Note kind="warn" action={<Button small onClick={() => void refetch()}>Try again</Button>}>This may be out of date. {messageOf(error)}</Note>}
      <div className="decks-notes">
        <NotSavedNote change={favorite} />
        <NotSavedNote change={duplicate} />
        <NotSavedNote change={remove} />
        <NotSavedNote change={emptyFolder.remove} />
      </div>
      <div className="decks-top">
        <SearchInput label="Search decks" value={typed} onChange={search} />
        <MenuButton label={`Sort: ${SORTS[filter.sort]}`} entries={(Object.keys(SORTS) as Sort[]).map((sort) => ({ label: SORTS[sort], checked: sort === filter.sort, onSelect: () => setSort(sort) }))}>
          <Icon name="sort" /><span className="decks-sort">{SORTS[filter.sort]}</span>
        </MenuButton>
        <Segmented
          label="Show as"
          value={tiles ? "tiles" : "list"}
          onChange={setLook}
          options={[{ value: "tiles", label: <><Icon name="tiles" /><span className="sr">Tiles</span></> }, { value: "list", label: <><Icon name="list" /><span className="sr">List</span></> }]}
        />
        <Button small onClick={() => setChosen(chosen ? undefined : new Set())}>{chosen ? "Done selecting" : "Select"}</Button>
        <MenuButton label="More" entries={[undo, { label: "Import a file", icon: "file", onSelect: () => setOpen({ what: "new", from: "file" }) }, { label: "Import from a link", icon: "download", onSelect: () => setOpen({ what: "new", from: "link" }) }]} />
      </div>
      <div className="decks-folders"><Chips label="Folders">
        <Chip on={filter.view === "all"} onChange={() => show("all")}>All {decks.length}</Chip>
        <Chip on={filter.view === "favorites"} icon={STAR} onChange={(on) => show(on ? "favorites" : "all")}>Favourites {favorites}</Chip>
        {folders.map((folder) => (
          <Chip key={folder.path} on={here === folder.path && filter.view !== "all"} onChange={(on) => show(on ? { folder: folder.path } : "all")}>
            {folderColor(folder.color) && <i className="decks-dot" style={{ background: folderColor(folder.color) }} aria-hidden="true" />}
            {folder.path} {folder.total_count}
          </Chip>
        ))}
        <Chip on={typeof filter.view === "object" && here === NO_FOLDER} onChange={(on) => show(on ? { folder: NO_FOLDER } : "all")}>{folderName(NO_FOLDER)} {loose}</Chip>
        <Button look="quiet" small onClick={() => setOpen({ what: "folder", parent: here })}><Icon name="plus" />Folder</Button>
      </Chips></div>
      {current && (
        <div className="decks-folder">
          <p>{current.description}</p>
          {(current.children?.length ?? 0) > 0 && <CheckBox label="With the folders inside" checked={filter.inside} onChange={(event) => setInside(event.target.checked)} />}
          <MenuButton
            label={`Folder ${current.name}`}
            entries={[
              { label: "Change folder", icon: "edit", onSelect: () => setOpen({ what: "folder", folder: current }) },
              { label: "New folder inside", icon: "plus", onSelect: () => setOpen({ what: "folder", parent: current.path }) },
              "line",
              { label: "Delete folder", icon: "trash", danger: true, onSelect: () => removeFolder(current) },
            ]}
          />
        </div>
      )}
      {filter.tags.length > 0 && (
        <Chips label="Tags">
          {allTags(decks).map((tag) => {
            const on = filter.tags.some((one) => one.toLowerCase() === tag.toLowerCase());
            return <Chip key={tag} icon="tag" on={on} onChange={() => setTags(on ? filter.tags.filter((one) => one.toLowerCase() !== tag.toLowerCase()) : [...filter.tags, tag])}>{tag}</Chip>;
          })}
          <Button look="quiet" small onClick={() => setTags([])}>Clear tags</Button>
        </Chips>
      )}
      {lastDeck && !filtered && !chosen && <p className="decks-last">Last open: <Link to={deckAddress(lastDeck)}>{lastDeck.display_name}</Link></p>}
      <span className="sr" role="status">{filtered && `${decksCounted(shown.length)} shown`}</span>
      {shown.length > 0 && !tiles && <div className="decks-head" aria-hidden="true"><span>Deck</span><span>What is in it</span><span>Key cards</span><span>Rules</span><span>Yours</span></div>}
      {shown.length > 0 ? (
        <KeptList
          label="Decks"
          className={tiles ? "decks decks--tiles" : "decks"}
          count={shown.length}
          keyAt={(index) => shown[index]!.key}
          render={(index) => {
            const deck = shown[index]!;
            return <DeckRow
              key={deck.key}
              deck={deck}
              tiles={tiles}
              select={chosen && { checked: chosen.has(deck.key), onChange: (on) => tick(deck.key, on) }}
              entries={entries(deck)}
              onFavorite={() => favorite.run({ folder: deck.folder, filename: deck.filename, on: !deck.favorite })}
              onTag={(tag) => setTags([...filter.tags.filter((one) => one !== tag), tag])}
            />;
          }}
        />
      ) : decks.length === 0 ? (
        <Empty icon="decks" title="No decks yet" action={<Button look="main" onClick={() => setOpen({ what: "new", from: "empty" })}>New deck</Button>}>Build one from your cards, or import a file or a link.</Empty>
      ) : (
        <Empty
          icon="search"
          title={filter.text ? "No deck matches the search" : "No deck here"}
          action={
            <Button look="main" onClick={showAll}>Show all decks</Button>
          }
        />
      )}
      <Proposals library={library} folder={here} />
      {marked && (
        <SelectionBar count={marked.length} unit="deck" onClear={() => setChosen(new Set())}>
          {marked.length < shown.length && <Button look="quiet" onClick={() => setChosen(new Set(shown.map(({ key }) => key)))}>Select all {shown.length} shown</Button>}
          <Button onClick={() => setOpen({ what: "move", decks: marked })}>Move to folder</Button>
          <Button look="danger" busy={remove.busy} onClick={() => remove.run(marked)}>Delete</Button>
        </SelectionBar>
      )}
      <NewDeckDialog from={open?.what === "new" ? open.from : undefined} folder={here} onClose={close} />
      {open?.what === "rename" && <RenameDeckDialog deck={open.deck} onClose={close} />}
      {open?.what === "move" && <MoveDecksDialog decks={open.decks} onClose={close} onMoved={() => setChosen(undefined)} />}
      {open?.what === "details" && <DetailsDialog deck={open.deck} known={allTags(decks)} details={detailsOf(decks?.find(({ folder, filename }) => folder === open.deck.folder && filename === open.deck.filename) ?? open.deck, library)} onClose={close} />}
      {open?.what === "export" && <ExportDialog deck={open.deck} total={open.deck.total_count} missing={open.deck.summary?.owned?.missing} count={from} onClose={close} />}
      {open?.what === "folder" && <FolderDialog folder={open.folder && (flatFolders(tree ?? []).find(({ path }) => path === open.folder!.path) ?? open.folder)} parent={open.parent ?? NO_FOLDER} onClose={close} onSaved={(path) => show({ folder: path })} />}
      {open?.what === "delete-folder" && <DeleteFolderDialog folder={open.folder} onClose={close} onDeleted={() => show("all")} />}
    </Page>
  );
}

function detailsOf(deck: DeckItem, library: ReturnType<typeof useOwnedLibrary>["library"]) {
  const covers = (deck.summary?.card_ids ?? []).map((image) => {
    const card = library?.cardOf.get(image);
    return { image, name: (card === undefined ? undefined : library!.cards.name[card]) ?? `Card ${image}` };
  });
  return { cover: deck.chosen_cover_id ?? null, covers, tags: deck.tags ?? [], format: deck.format_label ?? "", notes: deck.notes ?? "" };
}
