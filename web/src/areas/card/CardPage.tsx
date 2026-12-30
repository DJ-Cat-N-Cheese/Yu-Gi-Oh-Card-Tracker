import "./card.css";

import { useQuery } from "@tanstack/react-query";
import { type ReactNode, useEffect, useRef, useState } from "react";
import { useParams } from "react-router";

import { messageOf } from "../../api/errors";
import { cardPicture, printingId, setAddress } from "../../data/addresses";
import { keyOf } from "../../data/collectionChange";
import { useCopiesElsewhere } from "../../data/copiesElsewhere";
import { useCardReport } from "./report";
import { openPrinting, sharedCode, stacksOfCard, stacksOfPrinting } from "../../data/copies";
import { useUndoEntry } from "../../data/lastUndo";
import { entryOf, groupOf, idOfPrinting, type Library, printingName, printingPrice, printingWithId } from "../../data/library";
import type { CardScan } from "../../data/query/pictures";
import { rememberCard } from "../../data/recent";
import { useRowsInUse } from "../../data/rowsInUse";
import { collectionName, useOpenCollection, useOtherCollection } from "../../data/openCollection";
import { useOpenLibrary } from "../../data/openLibrary";
import { Button, ButtonLink } from "../../ui/Button";
import { Icon } from "../../ui/Icon";
import { Bone, Loading } from "../../ui/Loading";
import { loadLater } from "../../ui/loadLater";
import { KeptList } from "../../ui/keptPlaces";
import { MenuButton, type MenuEntry } from "../../ui/Menu";
import { Note } from "../../ui/Note";
import { Empty, Page } from "../../ui/Page";
import { Price } from "../../ui/Price";
import { RarityStamp } from "../../ui/Rarity";
import { Tabs } from "../../ui/Tabs";
import { useAddress } from "../../ui/useAddress";
import { useAddressTab } from "../../ui/useAddressTab";
import { useArrived } from "../../ui/useArrived";
import { useMedia } from "../../ui/useMedia";
import { CardmarketLink, type ProductLinkOf, useProductLink } from "./Cardmarket";
import { CardTextTab } from "./CardTextTab";
import { reloadPage } from "../../ui/reloadPage";
import { CopyRow } from "./CopyRow";
import { priceChartQuery } from "./data";
import { Gallery } from "./Gallery";
import { scansOfStack, stackWithKey, useCardPictures } from "./pictures";
import { PricesToday, WhatYouPaid } from "./PaidAndPrices";
import { PrintingsTab } from "./PrintingsTab";

/** Drawing the prices needs code that no other part of the page waits for. */
const chart = loadLater(() => import("../../ui/chart/PriceChart"));
const later = loadLater(() => import("./windows"));

/** The large picture is on its way before the page is. */
export function ahead({ cardId }: { cardId?: string | undefined }, search: URLSearchParams): void {
  new Image().src = cardPicture(Number(search.get("image") ?? cardId), "large");
}

export function Component() {
  const { cardId = "" } = useParams();
  const { library, error, pricesError, retry, open, isOld } = useOpenLibrary();
  if (error) {
    return (
      <Page title="Card">
        <Empty icon="warning" title="The card could not be loaded" action={<Button look="main" onClick={retry}>Try again</Button>}>Nothing is lost. {messageOf(error)}</Empty>
      </Page>
    );
  }
  if (!library) {
    return (
      <Page title="Card" beside={<Bone className="card-art" />}>
        <Loading lines={6} label="Loading the card" />
      </Page>
    );
  }
  const card = library.cardOf.get(Number(cardId));
  if (card === undefined) {
    return (
      <Page title="Card not found">
        <Empty icon="search" title="This card is not in the catalog" action={<ButtonLink look="main" to="/cards">To your cards</ButtonLink>} />
      </Page>
    );
  }
  return (
    <CardView
      key={library.cards.id[card]}
      library={library}
      card={card}
      file={open.file ?? undefined}
      isOld={isOld}
      problem={pricesError && <Note kind="warn" action={<Button small onClick={retry}>Try again</Button>}>The prices could not be loaded. {messageOf(pricesError)}</Note>}
    />
  );
}

const TABS = ["copies", "printings", "text"] as const;
/** Which window is open. The printing or copy it is about stays the same while it is open, so it is kept by name. */
type Window = { is: "add"; printing: string | undefined } | { is: "edit"; copy: string } | { is: "deck" | "correct" | "deleted" | "versions" } | { is: "price" | "artwork"; printing: string };

function CardView({ library, card, file, isOld, problem }: { library: Library; card: number; file: string | undefined; isOld: boolean; problem: ReactNode }) {
  const { cards, printings, rarities } = library;
  const [params, setParams] = useAddress();
  const code = params.get("code");
  const image = params.get("image");
  // The price and the actions need a printing also if the page was opened for the card as such; its pictures do not.
  const wanted = code ? { code, rarity: params.get("rarity") ?? "", image: image ? Number(image) : null } : undefined;
  const printing = openPrinting(library, card, wanted);
  const id = printing < 0 ? "" : idOfPrinting(library, printing);
  // A list of cards names a printing for the price only (`by=card`): nobody chose it.
  const chosen = wanted !== undefined && params.get("by") !== "card" && id === printingId(wanted) ? printing : undefined;
  const answer = useCardPictures(cards.id[card]!);
  const { data: pictures, arrived: hasPictures } = answer;
  const isWide = useMedia("(min-width: 700px)"); // on a phone everything stands below the pictures
  const undo = useUndoEntry();
  const [copy, setCopy] = useState<string>();
  const go = (to: string, byCard = false) =>
    setParams((before) => {
      const address = new URLSearchParams(to);
      const open = before.get("tab");
      if (open) address.set("tab", open);
      if (byCard) address.set("by", "card");
      return address;
    }, { replace: true, preventScrollReset: true });
  const show = (next: number, stack?: number) => {
    setCopy(stack === undefined || !library.collection ? undefined : keyOf(library.collection, stack));
    go(idOfPrinting(library, next));
  };
  const showAll = () => {
    setCopy(undefined);
    go(id, true);
  };
  // `?add=1`: from a list of cards that are missing. The window opens with the printing that was chosen there.
  const [open, setOpen] = useState<Window | undefined>(() => (params.has("add") ? { is: "add", printing: chosen === undefined ? undefined : id } : undefined));
  useOtherCollection(file, () => setOpen((now) => (now?.is === "edit" ? undefined : now))); // the one for a new copy asks
  const close = () => {
    setOpen(undefined);
    if (params.has("add")) {
      setParams((before) => {
        const address = new URLSearchParams(before);
        address.delete("add");
        return address;
      }, { replace: true, preventScrollReset: true });
    }
  };

  const name = cards.name[card]!;
  const stacks = stacksOfCard(library, card).filter((stack) => library.stacks.quantity[stack]! > 0);
  const { rows, stay } = useRowsInUse(stacks.map((stack) => {
    const { expected_quantity: _, ...entry } = entryOf(library, stack);
    return { key: `${file} ${JSON.stringify(entry)}`, library, stack, file };
  }));
  const copyRows = rows.filter(({ row }) => row.file === file);
  const copies = stacks.reduce((sum, stack) => sum + library.stacks.quantity[stack]!, 0);
  const { files: known, error: noFiles, from, openHere } = useOpenCollection();
  const files = known ?? [];
  const arrived = useArrived(!known && !noFiles); // a line above the copies names one of several
  const [saysWhere, setSaysWhere] = useState(false); // shown before it was known whether there are several: the line stays
  if (arrived && !known && !saysWhere) setSaysWhere(true);
  const elsewhere = useCopiesElsewhere(cards.id[card]!, file);
  // From "All collections": the page is about one that has the card. Only at first, not after the last copy is removed.
  const settled = useRef(from !== "all" || copies > 0 || params.has("add"));
  const all = groupOf(library.printingsOfCard, card);
  const cardId = cards.id[card]!;
  useEffect(() => rememberCard(cardId), [cardId]); // for "Last opened" in the quick search
  const [tab, setTab, followTab, isNewTab] = useAddressTab(TABS, copies > 0 ? "copies" : "printings", true); // the copies can be news
  useCardReport(tab, copies, file, from === "all");
  useEffect(() => {
    if (settled.current || !elsewhere) return;
    settled.current = true;
    if (!elsewhere[0]) return;
    openHere(elsewhere[0].file);
    followTab("copies");
  });
  const stack = copy === undefined ? undefined : stackWithKey(library, card, copy);
  const shownStack = stack !== undefined && library.stacks.printing[stack] === chosen ? stack : undefined;
  const ofPrinting = (entry: MenuEntry): MenuEntry[] => (printing >= 0 ? [entry] : []);
  const productLink = useProductLink(library, card, printing);
  const chooseVersion = () => setOpen({ is: "versions" });
  const more: MenuEntry[] = [
    ...ofPrinting({ label: "Enter a price", icon: "tag", onSelect: () => setOpen({ is: "price", printing: id }) }),
    ...ofPrinting({ label: "Add artwork", icon: "plus", onSelect: () => setOpen({ is: "artwork", printing: id }) }),
    ...(productLink.data?.recorded?.cardmarket ? [{ label: "Chosen Cardmarket version", icon: "check" as const, onSelect: chooseVersion }] : []),
    { label: "Correct card", icon: "edit", onSelect: () => setOpen({ is: "correct" }) },
    "line",
    ...ofPrinting({ label: "Open its set", icon: "sets", to: setAddress(library.sets[printings.set[printing]!]?.id ?? "") }),
    { label: "History of this card", icon: "history", to: `/history?card=${cards.id[card]}` },
    ...(pictures && pictures.deleted_scans.length > 0 ? [{ label: "Deleted scans", hint: `${pictures.deleted_scans.length}`, icon: "trash" as const, onSelect: () => setOpen({ is: "deleted" }) }] : []),
    "line",
    undo,
  ];
  const price = printing >= 0 && (
    <>
      <Price price={printingPrice(library, printing)} />
      <span>{sharedCode(library, stacksOfPrinting(library, printing)) ?? printings.code[printing]} <RarityStamp rarity={rarities[printings.rarity[printing]!]!} /></span>
      <CardmarketLink link={productLink} onChoose={chooseVersion} />
      {chosen !== undefined && all.length > 1 && <Button small look="quiet" onClick={showAll}>Show all printings</Button>}
    </>
  );
  return (
    <Page
      isOld={isOld}
      title={name}
      beside={<Gallery answer={answer} library={library} card={card} file={file} printing={chosen} stack={shownStack} onPrinting={(one) => show(one)} beside={price && <div className="card-gallery-price">{price}</div>} />}
      intro={<Facts library={library} card={card} />}
    >
      {!isWide && !hasPictures ? <Loading lines={6} label="Loading the card" /> : (
        <>
          {price && <p className="card-price">{price}</p>}
          {problem}
          <div className="card-actions">
            {file && <Button look="main" onClick={() => setOpen({ is: "add", printing: chosen === undefined ? undefined : id })}><Icon name="plus" />Add copy</Button>}
            <Button onClick={() => setOpen({ is: "deck" })}><Icon name="decks" />Add to deck</Button>
            <MenuButton label="More" entries={more} />
          </div>
          <Tabs
            label="About the card"
            value={tab}
            onChange={setTab}
            inert={isNewTab}
            tabs={[
              {
                value: "copies",
                label: `My copies ${copies.toLocaleString("en-US")}`,
                content: (
                  <div className="card-copies">
                    {file && arrived && (saysWhere || files.length > 1) && (
                      <p className="card-where">In <b>{collectionName(file)}</b></p>
                    )}
                    {!arrived ? <Loading lines={3} label="Loading your copies" /> : copyRows.length === 0 || !file ? <p>You have no copy of this card{file && files.length > 1 && " here"}.</p> : (
                    <KeptList
                      label="My copies"
                      count={copyRows.length}
                      keyAt={(index) => copyRows[index]!.row.key}
                      render={(index) => {
                        const { row, gone } = copyRows[index]!;
                        return <CopyRow
                          key={row.key}
                          library={row.library}
                          stack={row.stack}
                          file={file}
                          gone={gone}
                          onUse={(inUse) => stay(row, inUse)}
                          scans={pictures && scansOfStack(row.library, file, pictures.scans, row.stack)}
                          onOpen={() => !gone && show(library.stacks.printing[row.stack]!, row.stack)}
                          onEdit={() => library.collection && !gone && setOpen({ is: "edit", copy: keyOf(library.collection, row.stack) })}
                        />;
                      }}
                    />
                    )}
                    {/* Below the copies: it is known later than they are, and nothing may move under the finger. */}
                    {file && elsewhere && elsewhere.length > 0 && (
                      <p className="card-where">
                        <span>Also</span>
                        {elsewhere.map((other) => <Button key={other.file} small look="quiet" onClick={() => openHere(other.file)}>{other.copies.toLocaleString("en-US")} in {collectionName(other.file)}</Button>)}
                      </p>
                    )}
                  </div>
                ),
              },
              {
                value: "printings",
                label: `Printings ${all.length.toLocaleString("en-US")}`,
                content: <PrintingsTab library={library} card={card} onOpen={(one) => show(one)} onAdd={file ? (one) => setOpen({ is: "add", printing: idOfPrinting(library, one) }) : undefined} />,
              },
              { value: "text", label: "Card text", content: <CardTextTab library={library} card={card} /> },
            ]}
          />
          {printing >= 0 && <Prices key={id} library={library} card={card} printing={printing} />}
          {printing >= 0 && <PricesToday library={library} card={card} printing={printing} />}
          <WhatYouPaid library={library} card={card} printing={printing} file={file} />
          <Windows library={library} card={card} file={file} printing={printing} deleted={pictures?.deleted_scans ?? []} image={library.printings.image[printing] ?? cards.images[card]![0] ?? cards.id[card]!} productLink={productLink.data} open={open} onClose={close} />
        </>
      )}
    </Page>
  );
}

interface WindowsProps {
  library: Library;
  card: number;
  file: string | undefined;
  printing: number;
  image: number;
  deleted: readonly CardScan[];
  productLink: ProductLinkOf["data"];
  open: Window | undefined;
  onClose: () => void;
}

function Windows({ library, card, file, printing, image, deleted, productLink, open, onClose }: WindowsProps) {
  const { module: windows, failed } = later.useWindows(open !== undefined);
  if (!windows) {
    return failed && open ? (
      <Note kind="bad" action={<Button small onClick={reloadPage}>Reload the page</Button>}>This window could not be loaded.</Note>
    ) : null;
  }
  const about = { library, card, onClose };
  // After the catalog changed, the printing can be gone; then it is the one on the page.
  const of = (open && open.is !== "add" && "printing" in open ? printingWithId(library, card, open.printing) : undefined) ?? printing;
  return (
    <>
      {file && <windows.AddCopyDialog {...about} file={file} printing={open?.is === "add" ? open.printing : undefined} open={open?.is === "add"} />}
      {file && <windows.EditCopyDialog {...about} file={file} copy={open?.is === "edit" ? open.copy : undefined} />}
      <windows.AddToDeckDialog {...about} image={image} open={open?.is === "deck"} />
      <windows.DeletedScans library={library} scans={deleted} open={open?.is === "deleted"} onClose={onClose} />
      {printing >= 0 && <windows.CardmarketVersions library={library} printing={printing} link={productLink} open={open?.is === "versions"} onClose={onClose} />}
      <windows.CorrectCardDialog {...about} open={open?.is === "correct"} />
      {of >= 0 && <windows.EnterPriceDialog {...about} printing={of} open={open?.is === "price"} />}
      {of >= 0 && <windows.AddArtworkDialog {...about} printing={of} open={open?.is === "artwork"} />}
    </>
  );
}

const number = (word: string, value: number | null | undefined) => (typeof value === "number" ? `${word} ${value < 0 ? "?" : value}` : undefined);

function Facts({ library: { cards }, card }: { library: Library; card: number }) {
  const facts = [
    cards.attribute[card],
    number("Level", cards.level[card]),
    number("Link", cards.link[card]),
    number("Scale", cards.scale[card]),
    number("ATK", cards.attack[card]),
    number("DEF", cards.defense[card]),
    cards.archetype[card],
  ].filter(Boolean);
  return (
    <ul className="card-facts" aria-label="Facts">
      <li>{[cards.race[card], cards.type[card]].filter(Boolean).join(", ")}</li>
      {facts.map((fact) => <li key={fact}>{fact}</li>)}
    </ul>
  );
}

/** Comes after the rest of the page and has its place from the start, so nothing moves. */
function Prices({ library, card, printing }: { library: Library; card: number; printing: number }) {
  const names = printingName(library, printing);
  const { data, error, refetch } = useQuery(priceChartQuery(library.cards.id[card]!, names));
  const { module: drawing, failed } = chart.useLater(true);
  if ((error && !data) || failed) {
    return (
      <section aria-label="Price history">
        <Note kind="bad" action={<Button small onClick={() => void (failed ? reloadPage() : refetch())}>{failed ? "Reload the page" : "Try again"}</Button>}>
          The price history could not be loaded.{error && ` ${messageOf(error)}`}
        </Note>
      </section>
    );
  }
  if (!data || !drawing) return <div className="card-chart-waiting"><Loading lines={5} label="Loading the price history" /></div>;
  return <drawing.PriceChart history={data} name={library.cards.name[card]!} label={`${names.code}, ${names.rarity}`} why="It is known for the card, not for this printing." />;
}
