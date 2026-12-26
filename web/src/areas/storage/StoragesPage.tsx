import "./storage.css";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { messageOf } from "../../api/errors";
import { setPicture, storageAddress, storagePhoto } from "../../data/addresses";
import { useChoice } from "../../data/choice";
import { useUndoEntry } from "../../data/lastUndo";
import type { Library } from "../../data/library";
import { useOtherCollection } from "../../data/openCollection";
import { useOpenLibrary } from "../../data/openLibrary";
import { usePreferences } from "../../data/preferences";
import { overviewQuery, rowPicture } from "../../data/rowPicture";
import { type Contents, contentsOf, NO_CONTENTS, type Storage, storagesQuery } from "../../data/storages";
import { fold } from "../../data/text";
import { Button } from "../../ui/Button";
import { SmallPicture } from "../../ui/CatalogPicture";
import { SearchInput } from "../../ui/Field";
import { counted, Figures, TotalMoney, valueNotes } from "../../ui/Figures";
import { Icon } from "../../ui/Icon";
import { Link } from "../../ui/Link";
import { LoadingWall } from "../../ui/Loading";
import { loadLater } from "../../ui/loadLater";
import { reloadPage } from "../../ui/reloadPage";
import { MenuButton } from "../../ui/Menu";
import { Note } from "../../ui/Note";
import { Empty, Page } from "../../ui/Page";
import { useAddress } from "../../ui/useAddress";
import { describe } from "./layout";

const windows = loadLater(() => import("./windows"));
const SORTS = { name: "Name", copies: "Copies", value: "Value" } as const;
type SortKey = keyof typeof SORTS;
/** `-` is descending, as everywhere. */
const START = { name: "name", copies: "-copies", value: "-value" } as const;
const ORDERS = (Object.keys(SORTS) as SortKey[]).flatMap((key) => [key, `-${key}`]);
const turned = (order: string) => (order.startsWith("-") ? order.slice(1) : `-${order}`);

interface Place {
  /** Null: cards without a storage. */
  name: string | null;
  storage: Storage | undefined;
  detail: string;
  contents: Contents;
}

/** Binders and boxes, shown by the cards inside them. */
export function Component() {
  const { library, error, retry, open, isOld } = useOpenLibrary();
  const file = open.file ?? undefined;
  const storages = useQuery({ ...storagesQuery(file ?? ""), enabled: file !== undefined });
  const [params, setParams] = useAddress();
  const [making, setMaking] = useState(false);
  useOtherCollection(open.file, () => setMaking(false));
  const [last, setLast] = useChoice("storages.sort", START.name, ORDERS);
  const undo = useUndoEntry();
  const showPrices = usePreferences()?.cards?.prices ?? true;
  const { module: more, failed } = windows.useWindows(making);
  const put = (name: string, value: string) => setParams((before) => {
    const next = new URLSearchParams(before);
    if (value) next.set(name, value);
    else next.delete(name);
    return next;
  }, { replace: true, preventScrollReset: true });

  const problem = error ?? (storages.data ? null : storages.error);
  if (problem) {
    return (
      <Page title="Storage">
        <Empty icon="warning" title="Your storages could not be loaded" action={<Button look="main" onClick={() => { retry(); void storages.refetch(); }}>Try again</Button>}>Nothing is lost. {messageOf(problem)}</Empty>
      </Page>
    );
  }
  if (!library || (file && !storages.data)) return <Page title="Storage"><LoadingWall label="Loading your storages" count={12} /></Page>;

  const contents = contentsOf(library);
  const known = storages.data ?? [];
  const places: Place[] = [
    ...known.map((storage) => ({ name: storage.name, storage, detail: describe(storage), contents: contents.get(storage.name) ?? NO_CONTENTS })),
    // Copies can name a storage that nobody described.
    ...[...contents.keys()].filter((name): name is string => name !== null && known.every((one) => one.name !== name)).map((name) => ({ name, storage: undefined, detail: describe(undefined), contents: contents.get(name)! })),
  ];
  const text = params.get("q") ?? "";
  const words = fold(text).split(" ").filter(Boolean);
  const asked = params.get("sort") ?? "";
  const order = ORDERS.includes(asked) ? asked : last;
  const sort = order.replace("-", "") as SortKey;
  const direction = order === START[sort] ? 1 : -1;
  const setOrder = (next: string) => {
    put("sort", next);
    setLast(next);
  };
  const shown = places
    .filter(({ name, storage }) => words.every((word) => fold(`${name} ${storage?.type ?? ""} ${storage?.description ?? ""}`).includes(word)))
    .toSorted((a, b) => direction * (sort === "copies" ? b.contents.copies - a.contents.copies : sort === "value" ? b.contents.value.amount - a.contents.value.amount : 0) || (sort === "name" ? direction : 1) * a.name!.localeCompare(b.name!, "en", { numeric: true, sensitivity: "base" }));
  const without = contents.get(null);
  const all = [...contents.values()];
  const totals = {
    copies: all.reduce((sum, one) => sum + one.copies, 0),
    value: all.reduce((sum, { value }) => ({ ...sum, amount: sum.amount + value.amount, uncertain: sum.uncertain + value.uncertain, copiesWithoutPrice: sum.copiesWithoutPrice + value.copiesWithoutPrice, general: sum.general + value.general, copiesGeneral: sum.copiesGeneral + value.copiesGeneral }), NO_CONTENTS.value),
  };
  return (
    <Page
      isOld={isOld}
      title="Storage"
      actions={
        <div className="storage-top">
          <Figures totals={totals} showValue={showPrices} />
          {file && <Button look="main" onClick={() => setMaking(true)}><Icon name="plus" />New storage</Button>}
        </div>
      }
    >
      {places.length > 0 && (
        <div className="storage-bar">
          <SearchInput label="Search storage" value={text} onChange={(next) => put("q", next)} />
          <MenuButton
            label={`Sort: ${SORTS[sort]}`}
            entries={[
              ...(Object.keys(SORTS) as SortKey[]).map((key) => ({ label: SORTS[key], checked: key === sort, onSelect: () => setOrder(START[key]) })),
              "line",
              { label: "Reversed", checked: direction < 0, onSelect: () => setOrder(turned(order)) },
            ]}
          >
            <Icon name="sort" />{SORTS[sort]}
          </MenuButton>
          <MenuButton label="More" entries={[undo]} />
        </div>
      )}
      {places.length === 0 && (
        <Empty icon="storage" title="No storage yet" {...(file && { action: <Button look="main" onClick={() => setMaking(true)}><Icon name="plus" />New storage</Button> })}>
          {file ? "Add your binders and boxes to find cards again." : "There is no collection yet. Make one first."}
        </Empty>
      )}
      {(shown.length > 0 || (without && !text)) && (
        <ul className="storage-tiles" aria-label="Storages">
          {shown.map((place) => <StorageTile key={place.name} library={library} file={file!} place={place} showPrices={showPrices} />)}
          {without && !text && <StorageTile library={library} file={file!} place={{ name: null, storage: undefined, detail: "Cards without a place", contents: without }} showPrices={showPrices} />}
        </ul>
      )}
      {places.length > 0 && shown.length === 0 && text && <Empty icon="search" title="No storage matches" action={<Button onClick={() => put("q", "")}>Clear search</Button>} />}
      {failed && making && <Note kind="bad" action={<Button small onClick={reloadPage}>Reload the page</Button>}>This window could not be loaded.</Note>}
      {more && file && <more.StorageDialog open={making} file={file} names={places.map(({ name }) => name!)} onClose={() => setMaking(false)} />}
    </Page>
  );
}

function StorageTile({ library, file, place: { name, storage, detail, contents }, showPrices }: { library: Library; file: string; place: Place; showPrices: boolean }) {
  const { copies, value } = contents;
  return (
    <li className="storage-tile">
      <Link to={name === null ? "/cards?owned=owned&storages=" : storageAddress(name)}>
        <Cover library={library} file={file} storage={storage} stacks={contents.stacks} />
        <span className="storage-words">
          <b className="storage-name">{name ?? "No storage yet"}</b>
          <small>{detail}</small>
        </span>
        <span className="storage-sums">
          <span><Icon name="copies" /><b aria-hidden="true">{copies.toLocaleString("en-US")}</b><span className="sr">{counted(copies, "copy")}</span></span>
          {showPrices && <small><span className="sr">Value today: </span><TotalMoney of={contents} />{value.copiesGeneral > 0 && <span className="sr">, {valueNotes(value).join(", ")}</span>}</small>}
        </span>
      </Link>
    </li>
  );
}

/** The owner's photo, the picture of the product, or else the three most valuable cards inside. */
function Cover({ library, file, storage, stacks }: { library: Library; file: string; storage: Storage | undefined; stacks: readonly number[] }) {
  const overview = useQuery(overviewQuery).data;
  const [failed, setFailed] = useState<string>();
  const photo = storage?.image_path ? storagePhoto(file, storage.name, storage.image_path) : storage?.set_code ? setPicture(storage.set_code) : undefined;
  if (photo && photo !== failed) return <span className="storage-cover"><img className="storage-photo" src={photo} alt="" loading="lazy" onError={() => setFailed(photo)} /></span>;
  const pictures = [...new Set(stacks.slice(0, 12).map((stack) => {
    const printing = library.stacks.printing[stack]!;
    return rowPicture(library, overview, library.printings.card[printing]!, printing, [stack], { asCard: false, ownScans: false }).address;
  }))].filter((address) => address !== undefined).slice(0, 3);
  return (
    <span className="storage-cover">
      {pictures.length === 0 ? <Icon name="storage" /> : pictures.map((address) => <SmallPicture key={address} className="storage-fan" address={address} loading="lazy" decoding="async" />)}
    </span>
  );
}
