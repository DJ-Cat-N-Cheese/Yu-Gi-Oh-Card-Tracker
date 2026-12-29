import "./home.css";

import { type UseQueryResult, useQueries, useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";

import { messageOf } from "../../api/errors";
import { cardAddress, cardPicture } from "../../data/addresses";
import { summarise } from "../../data/copies";
import { homeQuery } from "../../data/home";
import { type Library, printingName, printingPrice } from "../../data/library";
import { money, pricesWords, type TotalValue } from "../../data/money";
import { collectionName, type OpenCollection } from "../../data/openCollection";
import { useOwnedLibrary } from "../../data/openLibrary";
import { evaluate, type Result, sortBy, type Totals } from "../../data/query/evaluate";
import { EMPTY_FILTER } from "../../data/query/filter";
import { lastFan, rememberFan } from "../../data/recent";
import { overviewQuery, rowPicture } from "../../data/rowPicture";
import { Button, ButtonLink } from "../../ui/Button";
import { CardTile } from "../../ui/CardTile";
import { SmallPicture } from "../../ui/CatalogPicture";
import { counted, valueNotes } from "../../ui/Figures";
import { Icon } from "../../ui/Icon";
import { Link } from "../../ui/Link";
import { Bone, Loading, LoadingWall } from "../../ui/Loading";
import { Note } from "../../ui/Note";
import { Empty, Page } from "../../ui/Page";
import { useAddress } from "../../ui/useAddress";
import { addedHere, addedQuery, percent, priceDays, type Status, sumsOf } from "./data";
import { Waiting } from "./Waiting";
import { WhatYouOwn } from "./WhatYouOwn";

const OWNED = { ...EMPTY_FILTER, owned: "owned" } as const;
const SHELF = 6;

/** What there is, what came in, and what waits. It changes nothing itself. */
export function Component() {
  const { library, error, pricesError, retry, open, isOld } = useOwnedLibrary(["open", "all"]);
  const status = useQuery(homeQuery);
  const [params, setParams] = useAddress();
  const top = useMemo(() => library && evaluate(library, { filter: OWNED, sort: sortBy("price"), view: "printings" }), [library]);
  const stacks = useMemo(() => library && evaluate(library, { filter: OWNED, sort: sortBy("name"), view: "stacks" }), [library]);
  if (error) {
    return (
      <Page title="Home">
        <Empty icon="warning" title="Your cards could not be loaded" action={<Button look="main" onClick={retry}>Try again</Button>}>Nothing is lost. {messageOf(error)}</Empty>
        <Waiting status={status} />
      </Page>
    );
  }
  const totals = top?.totals;
  const isEmpty = totals?.copies === 0;
  return (
    <Page
      title="Home"
      isOld={isOld}
      band={{
        className: isEmpty ? "home-band home-band--empty" : "home-band",
        before: <Fan library={library} top={top} />,
        below: (
          <>
            {!totals ? <Bone className="home-value-bone" /> : isEmpty ? (
              <p className="home-start"><b>{open.file === null && open.from === "open" ? "There is no collection yet" : "No cards yet"}</b> Scan your first cards, or add them by hand.</p>
            ) : <Value totals={totals} days={priceDays(library!, top!.printing)} open={open} pricesFailed={pricesError !== null} spent={status.data?.money} />}
            <div className="home-start-buttons">
              <ButtonLink look="main" to="/scan"><Icon name="camera" />Scan cards</ButtonLink>
              <ButtonLink to="/add"><Icon name="plus" />Add or remove</ButtonLink>
              <ButtonLink to="/import"><Icon name="file" />Import</ButtonLink>
            </div>
          </>
        ),
      }}
    >
      {params.get("scan") === "closed" && (
        <Note
          action={(
            <span className="home-note-actions">
              <ButtonLink small look="main" to="/scan">Back to Scan</ButtonLink>
              <Button small look="quiet" onClick={() => setParams({}, { replace: true, preventScrollReset: true })}>Close</Button>
            </span>
          )}
        >
          <b>The scan page was closed.</b> There was no input for 60 minutes. Your scanned cards are still there.
        </Note>
      )}
      {pricesError && <Note kind="warn" action={<Button small onClick={retry}>Try again</Button>}>The prices could not be loaded. {messageOf(pricesError)}</Note>}
      <div className="home">
        {!isEmpty && (library ? <AddedThisWeek library={library} open={open} /> : <section className="home-added"><h2>Added this week</h2><LoadingWall count={3} /></section>)}
        <Waiting status={status} />
        {!isEmpty && (library && stacks ? <WhatYouOwn library={library} stacks={stacks} file={open.from === "open" ? (open.file ?? undefined) : undefined} /> : <section className="home-own"><h2>What you own</h2><Loading lines={6} label="Loading what you own" /></section>)}
        <div className="home-figures">
          {library && totals && !isEmpty && <Collection library={library} totals={totals} />}
          <Money status={status} />
        </div>
      </div>
    </Page>
  );
}

const NO_PICTURES = [undefined, undefined, undefined];

/** The three most valuable cards, in the catalog's pictures. They are only decoration. Until the cards are known: those of the last time. */
function Fan({ library, top }: { library: Library | undefined; top: Result | undefined }) {
  const [last] = useState(lastFan);
  const known = useMemo(() => library && top && [...new Set(top.card.slice(0, 30))].slice(0, 3).flatMap((card) => library.cards.images[card]!.slice(0, 1)), [library, top]);
  useEffect(() => {
    if (known) rememberFan(known);
  }, [known]);
  const pictures = known ?? last ?? NO_PICTURES;
  if (pictures.length === 0) return null; // an empty collection
  return (
    <div className="home-fan" aria-hidden="true">
      {pictures.map((image, place) => <span key={place} className={`home-fan-${place}`}>{image !== undefined && <SmallPicture key={image} address={cardPicture(image)} decoding="async" />}</span>)}
    </div>
  );
}

function Value({ totals: { value, copies }, days, open, pricesFailed, spent }: { totals: Pick<Totals, "value" | "copies">; days: ReturnType<typeof priceDays>; open: OpenCollection; pricesFailed: boolean; spent: Status["money"] | undefined }) {
  const where = open.from === "all" ? "all collections" : collectionName(open.file ?? "");
  const bought = Object.entries(spent?.this_month ?? {}).filter(([, amount]) => amount !== 0);
  const none = pricesFailed || value.copiesWithoutPrice + value.copiesGeneral === copies;
  return (
    <>
      <p className="home-what"><Icon name="value" />Cards in {where}</p>
      <p className="home-value" data-tip={none && value.copiesGeneral === 0 ? undefined : tipOf(value)}>
        {none ? <span className="home-value-none">No prices</span> : <>{value.uncertain > 0 && <><span aria-hidden="true">≈ </span><span className="sr">about </span></>}{money(value.amount, value.currency)}</>}
      </p>
      <ul className="home-facts">
        {!none && days && <li>{pricesWords(...days)}</li>}
        {!pricesFailed && value.copiesGeneral > 0 && <li><b>≈ {money(value.general, value.currency)}</b> for {counted(value.copiesGeneral, "copy")} with only a card price</li>}
        {bought.length > 0 && <li><b>{sumsOf(Object.fromEntries(bought))}</b> bought this month{open.files && open.files.length > 1 && open.from !== "all" && ", all collections"}</li>}
        {!pricesFailed && value.copiesWithoutPrice > 0 && value.copiesWithoutPrice < copies && <li><b>{value.copiesWithoutPrice.toLocaleString("en-US")}</b> without price</li>}
      </ul>
    </>
  );
}
const tipOf = (value: TotalValue): string => ["Value today", ...valueNotes(value)].join("\n");

function AddedThisWeek({ library, open }: { library: Library; open: OpenCollection }) {
  const overview = useQuery(overviewQuery).data;
  const files = open.from === "all" ? (open.files ?? []) : open.file ? [open.file] : [];
  const answers = useQueries({ queries: files.map(addedQuery) });
  const failed = answers.find(({ error, data }) => error && !data);
  const isLoading = !failed && answers.some(({ data }) => !data);
  const added = isLoading || failed ? [] : addedHere(library, answers.map(({ data }) => data!));
  const copies = added.reduce((sum, one) => sum + one.copies, 0);
  return (
    <section className="home-added" aria-labelledby="home-added">
      <div className="home-head">
        <h2 id="home-added">Added this week</h2>
        {copies > 0 && <Link to="/cards?owned=owned&view=printings&sort=-changed">All {copies.toLocaleString("en-US")}<span className="sr"> copies</span></Link>}
      </div>
      {failed ? <Note kind="bad" action={<Button small onClick={() => answers.forEach(({ refetch }) => void refetch())}>Try again</Button>}>This could not be loaded. {messageOf(failed.error)}</Note>
        : isLoading ? <LoadingWall count={3} />
        : added.length === 0 ? <p className="small">Nothing in the last seven days. <Link to="/cards?owned=owned&view=printings&sort=-changed">See the newest cards</Link></p> : (
          <ul className="home-shelf" aria-label="Added this week">
            {added.slice(0, SHELF).map(({ printing, copies: count, stacks }) => {
              const { cards, printings, rarities } = library;
              const card = printings.card[printing]!;
              return (
                <CardTile
                  key={printing}
                  first
                  name={cards.name[card]!}
                  to={cardAddress(cards.id[card]!, printingName(library, printing))}
                  picture={rowPicture(library, overview, card, printing, stacks, { asCard: false, ownScans: false }).address}
                  count={count}
                  rarity={rarities[printings.rarity[printing]!]!}
                  price={printingPrice(library, printing)}
                  code={printings.code[printing]!}
                  copies={summarise(library, stacks)}
                />
              );
            })}
          </ul>
        )}
    </section>
  );
}

function Collection({ library, totals }: { library: Library; totals: Totals }) {
  const figures = [
    { icon: "copies", number: totals.copies, word: "copy" },
    { icon: "cards", number: totals.cards, word: "card", of: library.cards.id.length },
    { icon: "printings", number: totals.printings, word: "printing", of: library.printings.listed },
  ] as const;
  return (
    <section aria-labelledby="home-collection">
      <h2 id="home-collection">Collection</h2>
      <ul className="home-counts">
        {figures.map(({ icon, number, word, ...rest }) => {
          const [amount, name] = counted(number, word).split(" ");
          return (
            <li key={word}>
              <Icon name={icon} />
              <span><b>{amount}</b> {name}{"of" in rest && <small>{percent(number, rest.of)} of {rest.of.toLocaleString("en-US")}</small>}</span>
            </li>
          );
        })}
      </ul>
    </section>
  );
}


function Money({ status: { data, error } }: { status: UseQueryResult<Status> }) {
  if (error && !data) return null; // "Waiting for you" says so, and asks again for both
  const spent = data?.money;
  return (
    <section aria-labelledby="home-money">
      <h2 id="home-money">Money</h2>
      {!data ? <Loading lines={2} label="Loading the purchases" /> : !spent ? <Note kind="warn">The purchases could not be read.</Note>
        : spent.orders === 0 ? <p className="small">No purchases yet. An import of your orders adds them.</p> : (
          <dl className="home-money">
            <div><dt>Spent this month</dt><dd>{sumsOf(spent.this_month)}</dd></div>
            <div><dt>Spent in total</dt><dd>{sumsOf(spent.total)}</dd></div>
            <div><dt>Orders</dt><dd>{spent.orders.toLocaleString("en-US")}</dd></div>
          </dl>
        )}
      <p className="home-links"><Link to="/money/purchases">Purchases</Link><Link to="/money">Profit and loss</Link></p>
    </section>
  );
}
