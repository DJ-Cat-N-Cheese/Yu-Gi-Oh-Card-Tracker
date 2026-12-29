import "./sealed.css";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { useNavigate } from "react-router";

import { ApiError, messageOf } from "../../api/errors";
import { longDate, pricesWords } from "../../data/money";
import { centsOf, isRunning, type Opening, openingAddress, openingsQuery, ownPicture, useAsOpened, useOpeningNews } from "../../data/openings";
import { Button, ButtonLink } from "../../ui/Button";
import { Flag } from "../../ui/Flag";
import { Icon } from "../../ui/Icon";
import { LoadingRows } from "../../ui/Loading";
import { MenuButton, type MenuEntry } from "../../ui/Menu";
import { LedgerNote, ledgerState } from "../../ui/LedgerNote";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Empty, Page } from "../../ui/Page";
import { Price } from "../../ui/Price";
import { List, Row } from "../../ui/Row";
import { Tabs } from "../../ui/Tabs";
import { useAddress } from "../../ui/useAddress";
import { useAddressTab } from "../../ui/useAddressTab";
import { useArrived } from "../../ui/useArrived";
import { Continue } from "./Continue";
import { figuresQuery, oldStoragesQuery, ownPictureOf, productsQuery } from "./data";
import { Difference } from "./Difference";
import { OpenDialog } from "./OpenDialog";
import { ContentsDialog, oldKey, OldStorageDialog, OldStorages, StoredDialog, UnpackDialog, useRemoveProduct } from "./OtherDialogs";
import { PictureDialog } from "./PictureDialog";
import { PriceDialog } from "./PriceDialog";
import { ProductDetails } from "./ProductDetails";
import { ProductDialog, StockDialog } from "./ProductDialog";
import { ProductPicture } from "../../ui/ProductPicture";
import { Sparkline } from "./Sparkline";
import { closedLots, countOf, euro, euroOf, isWhole, languageOf, leftText, shownPrice, type Product, TYPES, worthOf } from "./words";

type Window = "add" | "edit" | "stock" | "open" | "unpack" | "contents" | "stored" | "picture" | "price" | "old";
const TABS = ["closed", "open", "opened", "sold"] as const;

export function Component() {
  const products = useQuery(productsQuery);
  const openings = useQuery(openingsQuery);
  const { data: old = [], isPending } = useQuery(oldStoragesQuery);
  const arrived = useArrived(isPending, useQuery(figuresQuery).isPending); // both stand above the products
  const [tab, setTab] = useAddressTab(TABS, "closed");
  const [params, setParams] = useAddress();
  // The scan page leads here with a product whose contents nobody has said yet.
  const [open, setOpen] = useState<{ is: Window; id?: string } | undefined>(() => (params.get("open") ? { is: "open", id: params.get("open")! } : undefined));
  const remove = useRemoveProduct();
  const [removing, setRemoving] = useState<string>();
  const navigate = useNavigate();
  useOpeningNews();
  const all = products.data ?? [];
  const chosen = useAsOpened(open?.id !== undefined && open.is !== "old", all.find(({ product }) => product.id === open?.id));
  const known = useAsOpened(open !== undefined, products.data) ?? all;
  const oldOne = useAsOpened(open?.is === "old", old.find((one) => oldKey(one) === open?.id));
  const running = openings.data?.filter(isRunning) ?? [];
  const finished = openings.data?.filter((one) => !isRunning(one)) ?? [];
  const closed = all.filter(({ stock }) => stock.sealed + stock.expected > 0 || stock.opening + stock.opened + stock.sold + stock.gone === 0);
  const gone = all.filter(({ stock }) => stock.sold + stock.gone > 0);
  const close = () => {
    setOpen(undefined);
    if (params.has("open")) setParams((before) => { const next = new URLSearchParams(before); next.delete("open"); return next; }, { replace: true, preventScrollReset: true });
  };
  const is = (window: Window) => open?.is === window;
  const show = params.get("product");
  const choose = (id: string | null) => setParams((before) => {
    const next = new URLSearchParams(before);
    if (id === null) next.delete("product");
    else next.set("product", id);
    return next;
  }, { replace: true, preventScrollReset: true });
  const entriesOf = ({ product, stock }: Product): MenuEntry[] => {
    const on = (window: Window) => () => setOpen({ is: window, id: product.id });
    return [
      { label: "Add copies", icon: "plus", onSelect: on("stock") },
      { label: "Change", icon: "edit", onSelect: on("edit") },
      ...(product.type === "case" ? [] : [{ label: "Cards in every copy", icon: "list", onSelect: on("contents") } as const]),
      { label: "Enter a price", icon: "value", onSelect: on("price") },
      ...(stock.sealed > 0 ? [{ label: "Mark as sold", icon: "money", onSelect: () => void navigate(`/money/purchases?sell=${encodeURIComponent(product.id)}`) } as const] : []),
      { label: "Where it is stored", icon: "sealed", onSelect: on("stored") },
      { label: product.picture ? "Change picture" : "Add picture", icon: "camera", onSelect: on("picture") },
      "line", { label: "Delete", icon: "trash", danger: true, onSelect: () => { setRemoving(product.name); remove.run({ id: product.id, name: product.name }); } },
    ];
  };
  const error = products.error ?? openings.error;
  const isLoaded = products.data !== undefined && openings.data !== undefined;
  const isReady = isLoaded && arrived;
  const last = running[0];
  return (
    <Page
      title="Sealed products" intro={isReady && all.length > 0 && <SealedFigures products={all} running={running} />}
      actions={<Button look="main" onClick={() => setOpen({ is: "add" })}><Icon name="plus" />Add product</Button>}
    >
      {error && !isLoaded && (ledgerState(error) ? <LedgerNote state={ledgerState(error)!} /> : <Note kind="bad" action={<Button small onClick={() => void Promise.all([products.refetch(), openings.refetch()])}>Try again</Button>}>{messageOf(error)}</Note>)}
      {!isReady && (isLoaded || !error) && <LoadingRows count={4} label="Loading the sealed products" />}
      {remove.problem?.saved === "no" && removing !== undefined && remove.problem.error instanceof ApiError && remove.problem.error.code === "conflict" ? (
        // Sending it again cannot help: what still refers to the product has to go first.
        <div role="alert">
          <Note kind="bad" action={<><ButtonLink small to={`/money/purchases?${new URLSearchParams({ q: removing })}`}>Show its purchases</ButtonLink><Button small look="quiet" onClick={remove.dismiss}>OK</Button></>}>{remove.problem.text}</Note>
        </div>
      ) : <NotSavedNote change={remove} />}
      {isReady && <OldStorages storages={old} onMove={(id) => setOpen({ is: "old", id })} />}
      {isReady && all.length === 0 && <Empty icon="sealed" title="No sealed products">Displays, packs and decks, with what they cost and what is inside.</Empty>}
      {isReady && all.length > 0 && (
        <Tabs
          label="Sealed products" value={tab} onChange={setTab}
          tabs={[
            {
              value: "closed", label: `Closed ${closed.length}`, content: (
                <div className="sealed-tab">
                  {last && <StillOpen opening={last} />}
                  {closed.length === 0 ? <Empty icon="sealed" title="Nothing is closed" /> : (
                    <>
                      <PriceDay products={closed} />
                      <div className="sealed-tiles">
                        {closed.map((one) => (
                          <Tile
                            key={one.product.id} item={one} entries={entriesOf(one)} isOpen={show === one.product.id} onShow={() => choose(show === one.product.id ? null : one.product.id)}
                            onOpen={() => setOpen({ is: one.stock.sealed === 0 ? "stock" : one.product.type === "case" ? "unpack" : "open", id: one.product.id })}
                          />
                        ))}
                      </div>
                    </>
                  )}
                </div>
              ),
            },
            { value: "open", label: `Being opened ${running.length}`, content: running.length === 0 ? <Empty icon="sealed" title="Nothing is being opened" /> : <div className="sealed-runs">{running.map((one) => <Run key={one.id} opening={one} />)}</div> },
            {
              value: "opened", label: `Opened ${finished.length}`, content: finished.length === 0 ? <Empty icon="sealed" title="Nothing was opened to the end yet" /> : (
                <List label="Opened">
                  {finished.map((one) => (
                    <Row
                      key={one.id} before={<ProductPicture own={ownPicture(one)} codes={one.set_codes} name={one.name} />} title={one.name} to={openingAddress(one.id)}
                      detail={[one.language, longDate(one.finished_on ?? one.opened_on), one.cost.total === null ? "price unknown" : `paid ${euroOf(one.cost.total)}`].filter(Boolean).join(", ")}
                      figure={isWhole(one) ? <Difference cents={centsOf(one.result.difference)!} /> : <small>{one.result.pulled_value === null ? "No price" : `at least ${euroOf(one.result.pulled_value)}`}</small>}
                    />
                  ))}
                </List>
              ),
            },
            {
              value: "sold", label: `Sold ${gone.length}`, content: gone.length === 0 ? <Empty icon="sealed" title="Nothing was sold" /> : (
                <List label="Sold">
                  {gone.map(({ product, stock }) => (
                    <Row
                      key={product.id} before={<ProductPicture own={ownPictureOf(product)} codes={product.set_codes ?? []} name={product.name} />} title={product.name} to="/money"
                      detail={[TYPES[product.type], stock.sold > 0 && `${stock.sold} sold`, stock.gone > 0 && `${stock.gone} given away or lost`].filter(Boolean).join(", ")}
                    />
                  ))}
                </List>
              ),
            },
          ]}
        />
      )}
      <ProductDialog open={is("add") || is("edit")} product={is("add") ? undefined : chosen} products={known} onClose={close} />
      <StockDialog open={is("stock")} product={chosen} onClose={close} />
      <OpenDialog open={is("open") && chosen !== undefined} product={chosen} openings={openings.data ?? []} onClose={close} />
      <UnpackDialog open={is("unpack")} product={chosen} onClose={close} />
      <ContentsDialog open={is("contents")} product={chosen} onClose={close} />
      <StoredDialog open={is("stored")} product={chosen} onClose={close} />
      <PictureDialog open={is("picture")} product={chosen} onClose={close} />
      <PriceDialog open={is("price")} product={chosen} onClose={close} />
      <OldStorageDialog open={is("old")} storage={oldOne} products={known} onClose={close} />
    </Page>
  );
}

function SealedFigures({ products, running }: { products: readonly Product[]; running: readonly Opening[] }) {
  const { data } = useQuery(figuresQuery);
  const copies = products.reduce((sum, { stock }) => sum + stock.sealed, 0);
  const packs = running.reduce((sum, { packs: { unopened } }) => sum + (unopened ?? 0), 0);
  const difference = centsOf(data?.unrealized);
  const { value_held: noPrice = 0, copies_held: noCost = 0 } = data?.unknown ?? {};
  return (
    <span className="sealed-figures">
      {data?.held_value && <span><b>{euroOf(data.held_value)}</b> today</span>}
      {data?.held_cost && <span><b>{euroOf(data.held_cost)}</b> paid</span>}
      {difference !== null && <b><Difference cents={difference} /></b>}
      <span><b>{copies.toLocaleString("en-US")}</b> {copies === 1 ? "product" : "products"}{packs > 0 && <> and <b>{packs.toLocaleString("en-US")}</b> {packs === 1 ? "pack" : "packs"}</>} closed</span>
      {noPrice > 0 && <span>{noPrice.toLocaleString("en-US")} without a price</span>}
      {noCost > 0 && <span>{noCost.toLocaleString("en-US")} with unknown cost</span>}
    </span>
  );
}

/** Said once above the list, instead of at every price. */
function PriceDay({ products }: { products: readonly Product[] }) {
  const days = products.flatMap(({ price }) => price?.price_date ?? []).toSorted();
  const words = pricesWords(days[0], days.at(-1));
  return words && <p className="small">{words}</p>;
}

function StillOpen({ opening }: { opening: Opening }) {
  return (
    <section className="sealed-band" aria-label={`${opening.name} is open`}>
      <ProductPicture own={ownPicture(opening)} codes={opening.set_codes} name={opening.name} />
      <div>
        <h2>{opening.name} is open</h2>
        <p>{leftText(opening)}</p>
        <div className="sealed-buttons">
          <Continue opening={opening} main />
          <ButtonLink look="quiet" to={openingAddress(opening.id)}>Show {countOf(opening.cards.recorded, "card")}</ButtonLink>
        </div>
      </div>
    </section>
  );
}

function Run({ opening }: { opening: Opening }) {
  const { result, cost, packs } = opening;
  const now = packs.started.find(({ pack }) => pack === packs.current);
  return (
    <article className="sealed-run">
      <ProductPicture own={ownPicture(opening)} codes={opening.set_codes} name={opening.name} />
      <div>
        <h2>{opening.name}</h2>
        <p>{cost.total === null ? "Price unknown" : `Paid ${euroOf(cost.total)}`}, opened {longDate(opening.opened_on)}</p>
        <p>{leftText(opening)}{now && now.size !== null && now.status === "in_progress" && `, pack ${now.pack} has ${now.recorded} of ${now.size}`}</p>
        <p>Pulled so far <b>{result.pulled_value === null ? "unknown" : euroOf(result.pulled_value)}</b>{result.uncertain_cards > 0 && `, ${countOf(result.uncertain_cards, "card")} without a sure price`}</p>
        <div className="sealed-buttons"><Continue opening={opening} /><ButtonLink look="quiet" to={openingAddress(opening.id)}>Show it</ButtonLink></div>
      </div>
    </article>
  );
}

function Tile({ item, entries, isOpen, onShow, onOpen }: { item: Product; entries: MenuEntry[]; isOpen: boolean; onShow: () => void; onOpen: () => void }) {
  const { product, stock, price, offer } = item;
  const worth = worthOf(item);
  const languages = [...new Set(closedLots(stock.lots).flatMap((lot) => languageOf(lot) ?? []))];
  const many = stock.sealed > 1;
  const each = centsOf(price?.amount);
  const offered = each === null ? centsOf(offer?.amount) : null;
  return (
    <>
      <article className={isOpen ? "sealed-tile sealed-tile--open" : "sealed-tile"}>
        <ProductPicture own={ownPictureOf(product)} codes={product.set_codes ?? []} name={product.name} />
        <div>
          <h2><button type="button" aria-expanded={isOpen} onClick={onShow}>{many && `${stock.sealed.toLocaleString("en-US")} × `}{product.name}</button></h2>
          <p>{languages.map((language) => <span key={language}><Flag language={language} /><span className="sr">{language} </span></span>)}{TYPES[product.type]}{stock.expected > 0 && `, ${stock.expected} on the way`}</p>
          {stock.sealed > 0 ? (
            <>
              <p className="sealed-price"><Price price={shownPrice(item)} />{worth.difference !== undefined && <Difference cents={worth.difference} />}</p>
              <p>{[many && each !== null && `${euro(each)} each`, many && offered !== null && "offer for one", worth.paid === undefined ? "price paid unknown" : `paid ${euro(worth.paid)}${stock.unknown_cost_copies > 0 ? `, ${stock.unknown_cost_copies} unknown` : ""}`].filter(Boolean).join(", ")}</p>
            </>
          ) : stock.expected === 0 && <p>No copies</p>}
          <div className="sealed-foot">
            <Sparkline product={product.id} />
            {(stock.sealed > 0 || stock.expected === 0) && <Button small onClick={onOpen}>{stock.sealed === 0 ? "Add copies" : product.type === "case" ? "Unpack" : "Open it"}<span className="sr">: {product.name}</span></Button>}
          </div>
        </div>
        <div className="sealed-menu"><MenuButton label={`More about ${product.name}`} entries={entries} /></div>
      </article>
      {isOpen && <ProductDetails item={item} />}
    </>
  );
}
