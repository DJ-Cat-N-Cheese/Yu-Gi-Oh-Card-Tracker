import "./card.css";

import { useQuery } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";
import { useParams, useSearchParams } from "react-router";

import { messageOf } from "../../api/errors";
import { printingParams } from "../../data/addresses";
import { openPrinting, stacksOfCard } from "../../data/copies";
import { useUndoEntry } from "../../data/lastUndo";
import { entryOf, groupOf, type Library, printingName, printingPrice } from "../../data/library";
import { useOpenLibrary } from "../../data/openLibrary";
import { Button, ButtonLink } from "../../ui/Button";
import { Icon } from "../../ui/Icon";
import { Bone, Loading } from "../../ui/Loading";
import { loadLater } from "../../ui/loadLater";
import { MenuButton, type MenuEntry } from "../../ui/Menu";
import { Note } from "../../ui/Note";
import { Empty, Page } from "../../ui/Page";
import { Price } from "../../ui/Price";
import { RarityStamp } from "../../ui/Rarity";
import { List } from "../../ui/Row";
import { Tabs } from "../../ui/Tabs";
import { CardTextTab } from "./CardTextTab";
import { CopyRow } from "./CopyRow";
import { priceChartQuery } from "./data";
import { Gallery } from "./Gallery";
import { PricesToday, WhatYouPaid } from "./PaidAndPrices";
import { PrintingsTab } from "./PrintingsTab";

/** Drawing the prices needs code that no other part of the page waits for. */
const chart = loadLater(() => import("../../ui/chart/PriceChart"));
const later = loadLater(() => import("./windows"));

export function Component() {
  const { cardId = "" } = useParams();
  const { library, error, pricesError, retry, open } = useOpenLibrary();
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
      key={card}
      library={library}
      card={card}
      file={open.file ?? undefined}
      problem={pricesError && <Note kind="warn" action={<Button small onClick={retry}>Try again</Button>}>The prices could not be loaded. {messageOf(pricesError)}</Note>}
    />
  );
}

type Tab = "copies" | "printings" | "text";
/** Which window is open. The printing it is about stays the same while it is open. */
type Window = { is: "add"; printing: number | undefined } | { is: "edit"; stack: number } | { is: "deck" | "correct" } | { is: "price" | "artwork"; printing: number };

function CardView({ library, card, file, problem }: { library: Library; card: number; file: string | undefined; problem: ReactNode }) {
  const { cards, printings, rarities } = library;
  const [params, setParams] = useSearchParams();
  const code = params.get("code");
  const image = params.get("image");
  // The price and the actions need a printing also if the page was opened for the card as such; its pictures do not.
  const printing = openPrinting(library, card, code ? { code, rarity: params.get("rarity") ?? "", image: image ? Number(image) : null } : undefined);
  // A list of cards names a printing for the price only (`by=card`): nobody chose it.
  const chosen = printing >= 0 && params.get("by") !== "card" && `${printingParams(printingName(library, printing))}` === `${params}` ? printing : undefined;
  const undo = useUndoEntry();
  const [stack, setStack] = useState<number>();
  const show = (next: number, copies?: number) => {
    setStack(copies);
    setParams(printingParams(printingName(library, next)), { replace: true, preventScrollReset: true });
  };
  const showAll = () => {
    setStack(undefined);
    setParams([...printingParams(printingName(library, printing)), ["by", "card"]], { replace: true, preventScrollReset: true });
  };
  const [open, setOpen] = useState<Window>();

  const name = cards.name[card]!;
  const stacks = stacksOfCard(library, card).filter((one) => library.stacks.quantity[one]! > 0);
  const copies = stacks.reduce((sum, one) => sum + library.stacks.quantity[one]!, 0);
  const all = groupOf(library.printingsOfCard, card);
  const [tab, setTab] = useState<Tab>(copies > 0 ? "copies" : "printings");
  // A stack is a position in the library; after a change it can be another copy.
  const shownStack = stack !== undefined && stacks.includes(stack) && library.stacks.printing[stack] === chosen ? stack : undefined;
  const ofPrinting = (entry: MenuEntry): MenuEntry[] => (printing >= 0 ? [entry] : []);
  const more: MenuEntry[] = [
    ...ofPrinting({ label: "Enter a price", icon: "tag", onSelect: () => setOpen({ is: "price", printing }) }),
    ...ofPrinting({ label: "Add artwork", icon: "plus", onSelect: () => setOpen({ is: "artwork", printing }) }),
    { label: "Correct card", icon: "edit", onSelect: () => setOpen({ is: "correct" }) },
    "line",
    undo,
  ];
  return (
    <Page
      title={name}
      beside={<Gallery library={library} card={card} file={file} printing={chosen} stack={shownStack} onPrinting={(one) => show(one)} />}
      intro={<Facts library={library} card={card} />}
    >
      {printing >= 0 && (
        <p className="card-price">
          <Price price={printingPrice(library, printing)} />
          <span>{printings.code[printing]}</span>
          <RarityStamp rarity={rarities[printings.rarity[printing]!]!} />
          {chosen !== undefined && all.length > 1 && <Button small look="quiet" onClick={showAll}>Show all printings</Button>}
        </p>
      )}
      {problem}
      <div className="card-actions">
        {file && printing >= 0 && <Button look="main" onClick={() => setOpen({ is: "add", printing: chosen })}><Icon name="plus" />Add copy</Button>}
        <Button onClick={() => setOpen({ is: "deck" })}><Icon name="decks" />Add to deck</Button>
        <MenuButton label="More" entries={more} />
      </div>
      <Tabs
        label="About the card"
        value={tab}
        onChange={setTab}
        tabs={[
          {
            value: "copies",
            label: `My copies ${copies.toLocaleString("en-US")}`,
            content: copies === 0 || !file ? <p>You have no copy of this card.</p> : (
              <List label="My copies">
                {stacks.map((one) => {
                  const { expected_quantity: _, ...entry } = entryOf(library, one);
                  return (
                    <CopyRow
                      key={`${file} ${JSON.stringify(entry)}`}
                      library={library}
                      stack={one}
                      file={file}
                      onOpen={() => show(library.stacks.printing[one]!, one)}
                      onEdit={() => setOpen({ is: "edit", stack: one })}
                    />
                  );
                })}
              </List>
            ),
          },
          {
            value: "printings",
            label: `Printings ${all.length.toLocaleString("en-US")}`,
            content: <PrintingsTab library={library} card={card} onOpen={(one) => show(one)} onAdd={file ? (one) => setOpen({ is: "add", printing: one }) : undefined} />,
          },
          { value: "text", label: "Card text", content: <CardTextTab library={library} card={card} /> },
        ]}
      />
      {printing >= 0 && <Prices key={printing} library={library} card={card} printing={printing} />}
      {printing >= 0 && <PricesToday library={library} card={card} printing={printing} />}
      <WhatYouPaid library={library} card={card} />
      <Windows library={library} card={card} file={file} printing={printing} image={library.printings.image[printing] ?? cards.images[card]![0] ?? cards.id[card]!} open={open} onClose={() => setOpen(undefined)} />
    </Page>
  );
}

interface WindowsProps {
  library: Library;
  card: number;
  file: string | undefined;
  printing: number;
  image: number;
  open: Window | undefined;
  onClose: () => void;
}

function Windows({ library, card, file, printing, image, open, onClose }: WindowsProps) {
  const { module: windows, failed } = later.useLater(open !== undefined);
  if (!windows) {
    return failed && open ? (
      <Note kind="bad" action={<Button small onClick={() => window.location.reload()}>Reload the page</Button>}>This window could not be loaded.</Note>
    ) : null;
  }
  const about = { library, card, onClose };
  const of = open && open.is !== "add" && "printing" in open ? open.printing : printing;
  return (
    <>
      {file && printing >= 0 && <windows.AddCopyDialog {...about} file={file} printing={open?.is === "add" ? open.printing : undefined} open={open?.is === "add"} />}
      {file && <windows.EditCopyDialog {...about} file={file} stack={open?.is === "edit" ? open.stack : undefined} />}
      <windows.AddToDeckDialog {...about} image={image} open={open?.is === "deck"} />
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
        <Note kind="bad" action={<Button small onClick={() => (failed ? window.location.reload() : void refetch())}>{failed ? "Reload the page" : "Try again"}</Button>}>
          The price history could not be loaded.{error && ` ${messageOf(error)}`}
        </Note>
      </section>
    );
  }
  if (!data || !drawing) return <div className="card-chart-waiting"><Loading lines={5} label="Loading the price history" /></div>;
  return <drawing.PriceChart history={data} name={library.cards.name[card]!} label={`${names.code}, ${names.rarity}`} why="It is known for the card, not for this printing." />;
}
