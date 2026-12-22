import "./card.css";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useEffect, useState } from "react";
import { useParams, useSearchParams } from "react-router";

import { ApiError, messageOf } from "../../api/errors";
import { cardPicture, printingId } from "../../data/addresses";
import { refreshAfterVersionChange, textsQuery } from "../../data/catalog";
import { openPrinting, stacksOfCard, stacksOfPrinting, summarise } from "../../data/copies";
import { copiesOf, entryOf, groupOf, idOfPrinting, type Library, printingName, printingPrice } from "../../data/library";
import { useUndoEntry } from "../../data/lastUndo";
import { useRowsInUse } from "../../data/rowsInUse";
import { useOpenLibrary } from "../../data/openLibrary";
import { Button, ButtonLink } from "../../ui/Button";
import { counted } from "../../ui/Figures";
import { Icon } from "../../ui/Icon";
import { Bone, Loading } from "../../ui/Loading";
import { loadLater } from "../../ui/loadLater";
import { MenuButton } from "../../ui/Menu";
import { Note } from "../../ui/Note";
import { Empty, Page } from "../../ui/Page";
import { Price } from "../../ui/Price";
import { RarityStamp } from "../../ui/Rarity";
import { List, Row, Thumb } from "../../ui/Row";
import { Tabs } from "../../ui/Tabs";
import { useAddressTab } from "../../ui/useAddressTab";
import { VirtualList } from "../../ui/Virtual";
import { reloadPage } from "../../ui/reloadPage";
import { AddCopyDialog } from "./AddCopyDialog";
import { CopyRow } from "./CopyRow";
import { priceChartQuery } from "./data";

/** Drawing the prices needs code that no other part of the page waits for. */
const chart = loadLater(() => import("../../ui/chart/PriceChart"));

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

function CardView({ library, card, file, isOld, problem }: { library: Library; card: number; file: string | undefined; isOld: boolean; problem: ReactNode }) {
  const { cards, printings, rarities } = library;
  const [params, setParams] = useSearchParams();
  const [adding, setAdding] = useState(false);
  const undo = useUndoEntry();
  const code = params.get("code");
  const image = params.get("image");
  const wanted = code ? { code, rarity: params.get("rarity") ?? "", image: image ? Number(image) : null } : undefined;
  const printing = openPrinting(library, card, wanted);
  const id = printing < 0 ? "" : idOfPrinting(library, printing);
  const isChosen = wanted !== undefined && params.get("by") !== "card" && id === printingId(wanted);
  const show = (next: number) =>
    setParams((before) => {
      const address = new URLSearchParams(idOfPrinting(library, next));
      const open = before.get("tab");
      if (open) address.set("tab", open);
      return address;
    }, { replace: true, preventScrollReset: true });

  const name = cards.name[card]!;
  const stacks = stacksOfCard(library, card).filter((stack) => library.stacks.quantity[stack]! > 0);
  const { rows, stay } = useRowsInUse(stacks.map((stack) => {
    const { expected_quantity: _, ...entry } = entryOf(library, stack);
    return { key: `${file} ${JSON.stringify(entry)}`, library, stack, file };
  }));
  const copyRows = rows.filter(({ row }) => row.file === file);
  const copies = stacks.reduce((sum, stack) => sum + library.stacks.quantity[stack]!, 0);
  const all = groupOf(library.printingsOfCard, card);
  const [tab, setTab] = useAddressTab(TABS, copies > 0 ? "copies" : "printings");
  return (
    <Page
      isOld={isOld}
      title={name}
      beside={<CardPicture key={id} library={library} card={card} printing={printing} />}
      intro={<Facts library={library} card={card} />}
    >
      {printing >= 0 && (
        <p className="card-price">
          <Price price={printingPrice(library, printing)} />
          <span>{printings.code[printing]}</span>
          <RarityStamp rarity={rarities[printings.rarity[printing]!]!} />
        </p>
      )}
      {problem}
      {file && printing >= 0 && (
        <div className="card-actions">
          <Button look="main" onClick={() => setAdding(true)}><Icon name="plus" />Add copy</Button>
          <MenuButton label="More" entries={[undo]} />
        </div>
      )}
      <Tabs
        label="About the card"
        value={tab}
        onChange={setTab}
        tabs={[
          {
            value: "copies",
            label: `My copies ${copies.toLocaleString("en-US")}`,
            content: copyRows.length === 0 || !file ? <p>You have no copy of this card.</p> : (
              <List label="My copies">
                {copyRows.map(({ row, gone }) => (
                  <CopyRow
                    key={row.key}
                    library={row.library}
                    stack={row.stack}
                    file={file}
                    gone={gone}
                    onUse={(inUse) => stay(row, inUse)}
                    onOpen={() => !gone && show(library.stacks.printing[row.stack]!)}
                  />
                ))}
              </List>
            ),
          },
          { value: "printings", label: `Printings ${all.length.toLocaleString("en-US")}`, content: <Printings library={library} card={card} all={all} onOpen={show} /> },
          { value: "text", label: "Card text", content: <CardText library={library} card={card} /> },
        ]}
      />
      {printing >= 0 && <Prices key={id} library={library} card={card} printing={printing} />}
      {file && printing >= 0 && <AddCopyDialog open={adding} onClose={() => setAdding(false)} library={library} file={file} card={card} printing={isChosen ? id : undefined} />}
    </Page>
  );
}

/** The picture of the catalog; a scan is never what opens. Below it in words which copies of this printing there are. */
function CardPicture({ library, card, printing }: { library: Library; card: number; printing: number }) {
  const images = library.cards.images[card]!;
  const [shown, setShown] = useState(library.printings.image[printing] ?? images[0]);
  const [failed, setFailed] = useState<string[]>([]);
  // The large picture may not be there yet, and then the normal one is.
  const source = shown === undefined ? undefined : [cardPicture(shown, "large"), cardPicture(shown)].find((address) => !failed.includes(address));
  const own = printing < 0 ? undefined : summarise(library, stacksOfPrinting(library, printing));
  const name = library.cards.name[card]!;
  return (
    <figure className="card-picture">
      <span className={source ? "card-art grown" : "card-art card-art--none"}>
        {source ? <img src={source} alt={name} onError={() => setFailed([...failed, source])} /> : name}
      </span>
      <figcaption>
        <b>Catalog picture</b>
        {own?.words.map((words) => <span key={words}>{words}</span>)}
      </figcaption>
      {images.length > 1 && (
        <div className="card-artworks" role="group" aria-label="Artworks">
          {images.map((image, index) => (
            <button key={image} type="button" aria-pressed={image === shown} aria-label={`Artwork ${index + 1}`} onClick={() => setShown(image)}>
              <img src={cardPicture(image)} alt="" loading="lazy" />
            </button>
          ))}
        </div>
      )}
    </figure>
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

function Printings({ library, card, all, onOpen }: { library: Library; card: number; all: Int32Array; onOpen: (printing: number) => void }) {
  const { printings, sets, rarities, cards } = library;
  if (all.length === 0) return <p>The catalog lists no printing of this card.</p>;
  return (
    <VirtualList
      id={`printings-${cards.id[card]}`}
      label="Printings"
      count={all.length}
      render={(row) => {
        const printing = all[row]!;
        const image = printings.image[printing] ?? cards.images[card]![0];
        const copies = copiesOf(library, printing);
        return (
          <Row
            key={`${row} ${idOfPrinting(library, printing)}`}
            title={<>{printings.code[printing]} <RarityStamp rarity={rarities[printings.rarity[printing]!]!} /></>}
            detail={[sets[printings.set[printing]!]!.name, copies > 0 && counted(copies, "copy")].filter(Boolean).join(" · ")}
            before={<Thumb picture={image === undefined ? undefined : cardPicture(image)} />}
            figure={<Price price={printingPrice(library, printing)} />}
            onOpen={() => onOpen(printing)}
          />
        );
      }}
    />
  );
}

/** Texts stand in the order of the cards, so they have to be of the same catalog as `library`. */
function CardText({ library, card }: { library: Library; card: number }) {
  const client = useQueryClient();
  const { data, error, refetch } = useQuery(textsQuery(library.version));
  useEffect(() => refreshAfterVersionChange(client, error), [client, error]);
  const isOld = error instanceof ApiError && error.code === "version_changed"; // the new catalog is on its way
  if (error && !data && !isOld) return <Note kind="bad" action={<Button small onClick={() => void refetch()}>Try again</Button>}>{messageOf(error)}</Note>;
  if (!data) return <Loading lines={4} label="Loading the text" />;
  return <p className="card-text">{data.text[card] || "There is no text for this card."}</p>;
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
