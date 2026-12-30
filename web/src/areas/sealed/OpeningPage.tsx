import "./sealed.css";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { useNavigate, useParams } from "react-router";

import { ApiError, messageOf } from "../../api/errors";
import { cardPicture } from "../../data/addresses";
import { longDate } from "../../data/money";
import { centsOf, imageOf, isRunning, type OpeningDetail, openingAddress, openingQuery, ownPicture, type Pack, packWorth, useOpeningNews, useScanInto } from "../../data/openings";
import { sessionQuery } from "../../data/scan";
import { Button, ButtonLink } from "../../ui/Button";
import { EndPackDialog } from "../../ui/EndPack";
import { Fold } from "../../ui/Fold";
import { LoadingRows } from "../../ui/Loading";
import { MenuButton, type MenuEntry } from "../../ui/Menu";
import { LedgerNote, ledgerState } from "../../ui/LedgerNote";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { PackPlaces } from "../../ui/PackPlaces";
import { Empty, Page } from "../../ui/Page";
import { Progress } from "../../ui/Progress";
import { List, Row, Thumb } from "../../ui/Row";
import { useArrived } from "../../ui/useArrived";
import { Continue } from "./Continue";
import { Difference } from "./Difference";
import { FinishDialog } from "./FinishDialog";
import { ChangeOpeningDialog, PacksDialog } from "./OpeningDialogs";
import { ProductPicture } from "../../ui/ProductPicture";
import { PullTile } from "./PullTile";
import { type Into, intoText, TickDialog } from "./TickDialog";
import { useOpeningAct } from "./useOpening";
import { bestFirst, closedWorth, countOf, euro, euroOf, isWhole, notScanned, packName, packsOf, pullName, valueOf } from "./words";

type Window = "finish" | "change" | "take" | "back" | "end";
interface Tick { slots: Record<string, number> | undefined; say: string }
const BEST = 6;

export function Component() {
  const { openingId = "" } = useParams();
  const { data, error, refetch } = useQuery(openingQuery(openingId));
  useOpeningNews();
  const arrived = useArrived(useQuery(sessionQuery).isPending); // it says whether "Continue later" stands before the others
  if (error instanceof ApiError && error.status === 404) return <Page title="Opened product"><Empty icon="sealed" title="This product is not open" action={<ButtonLink to="/sealed">Sealed products</ButtonLink>}>Perhaps the opening was taken back.</Empty></Page>;
  if (data && arrived) return <Opened key={data.id} opening={data} />;
  return (
    <Page title="Opened product">
      {error && !data ? ledgerState(error) ? <LedgerNote state={ledgerState(error)!} /> : <Note kind="bad" action={<Button small onClick={() => void refetch()}>Try again</Button>}>{messageOf(error)}</Note> : <LoadingRows count={5} label="Loading the opened product" />}
    </Page>
  );
}

function Opened({ opening }: { opening: OpeningDetail }) {
  const go = useNavigate();
  const [open, setOpen] = useState<Window>();
  const act = useOpeningAct(opening, ({ do: done }) => {
    if (done === "cancel") void go("/sealed");
  });
  // Ticked cards go into the collection. Where is asked with the first one.
  const [into, setInto] = useState<Into>();
  const [asked, setAsked] = useState<{ tick?: Tick }>();
  const tick = (slots: Tick["slots"], say: string) => (into ? act.run({ do: "tick", slots, say, into }) : setAsked({ tick: { slots, say } }));
  const running = isRunning(opening);
  const { packs, cards, cost, pulls, name } = opening;
  const close = () => setOpen(undefined);
  const now = packs.started.find(({ pack, status }) => pack === packs.current && status === "in_progress");
  const best = bestFirst(pulls).slice(0, BEST);
  const entries: MenuEntry[] = [
    { label: "Change", hint: "Name, packs, day, how the cost is shared", icon: "edit", onSelect: () => setOpen("change") },
    ...(running && (packs.unopened ?? 0) > 0 ? [{ label: "Take closed packs out", hint: "To keep, sell or open them one by one", icon: "sealed", onSelect: () => setOpen("take") } as const] : []),
    ...(running && packs.taken_out > 0 ? [{ label: "Put packs back", icon: "undo", onSelect: () => setOpen("back") } as const] : []),
    ...(cost.cards_without_price + cost.cards_with_low_confidence > 0 ? [{ label: "Look for prices again", hint: "For cards without a sure one", icon: "refresh", onSelect: () => act.run({ do: "prices", resettle: !running, say: `Looked for prices of ${name}` }) } as const] : []),
    ...(running ? [] : [{ label: "Open again", hint: "To record more cards", icon: "undo", onSelect: () => act.run({ do: "reopen", say: `${name} is open again` }) } as const]),
    "line",
    { label: "It was not opened", hint: "Closed again; its cards stay in the collection", icon: "trash", danger: true, onSelect: () => act.run({ do: "cancel", say: `${name} is closed again` }) },
  ];
  return (
    <Page
      title={name}
      intro={[cost.total === null ? "Price unknown" : `${euroOf(cost.total)} paid`, `opened ${longDate(opening.opened_on)}`, opening.finished_on && `finished ${longDate(opening.finished_on)}`].filter(Boolean).join(", ")}
      actions={
        <div className="sealed-actions">
          {running && <Later opening={opening} />}
          {running ? <Button onClick={() => setOpen("finish")}>Finish</Button> : <ButtonLink to="/money">Show in profit and loss</ButtonLink>}
          {opening.status === "running" && <Continue opening={opening} main />}
          <MenuButton label={`More about ${name}`} entries={entries} />
        </div>
      }
      beside={
        <div className="sealed-beside">
          <ProductPicture own={ownPicture(opening)} codes={opening.set_codes} name={name} />
          <Squares opening={opening} />
          <p className="small">{typeof cards.expected === "number" ? `${cards.recorded.toLocaleString("en-US")} of ${countOf(cards.expected, "card")} recorded` : `${countOf(cards.recorded, "card")} recorded`}</p>
        </div>
      }
    >
      <NotSavedNote change={act} />
      <Result opening={opening} />
      {cards.undecided > 0 && <Note kind="warn" action={<ButtonLink small to="/review">Review</ButtonLink>}>{countOf(cards.undecided, "card")} of it {cards.undecided === 1 ? "waits" : "wait"} in Review.</Note>}
      {cost.split_rule === "unknown" && <Note kind="warn" action={<Button small onClick={() => setOpen("change")}>Enter it</Button>}>The cost of each card needs the number of cards per pack.</Note>}
      {now && running && <Current opening={opening} pack={now} onEnd={() => setOpen("end")} />}
      {running && <Contents opening={opening} busy={act.busy} into={into} onChange={() => setAsked({})} onTick={tick} />}
      <TickDialog open={asked !== undefined} opening={opening} start={into} isFirst={asked?.tick !== undefined} onClose={() => setAsked(undefined)} onChoose={(choice) => { setInto(choice); setAsked(undefined); if (asked?.tick) act.run({ do: "tick", ...asked.tick, into: choice }); }} />
      {best.length > 0 ? (
        <section className="sealed-section" aria-label="Best pulls">
          <div className="sealed-head"><h2>Best pulls</h2><ButtonLink look="quiet" small to={`${openingAddress(opening.id)}/cards`}>All {pulls.length.toLocaleString("en-US")}<span className="sr"> cards</span></ButtonLink></div>
          <ul className="sealed-wall">{best.map((pull) => <PullTile key={pull.id} pull={pull} />)}</ul>
        </section>
      ) : <Empty icon="cards" title="No cards recorded yet">Scan them, and they appear here with their pack.</Empty>}
      <PackByPack opening={opening} onReopen={(pack) => act.run({ do: "pack", pack, closed: false, say: `${packName(pack)} is open again` })} />
      <Shared opening={opening} />
      <FinishDialog open={open === "finish"} opening={opening} onClose={close} />
      <ChangeOpeningDialog open={open === "change"} opening={opening} onClose={close} />
      <PacksDialog open={open === "take" || open === "back"} back={open === "back"} opening={opening} onClose={close} />
      <EndPackDialog open={open === "end"} opening={opening} pack={now} onClose={close} />
    </Page>
  );
}

/** Only while cards go into it: other cards can be scanned in between. */
function Later({ opening }: { opening: OpeningDetail }) {
  const { data } = useQuery(sessionQuery);
  const into = useScanInto();
  return <>{data?.products.scanning_into === opening.id && <Button busy={into.busy} onClick={() => into.run(null)}>Continue later</Button>}<NotSavedNote change={into} /></>;
}

const MOST_SQUARES = 60;
function Squares({ opening: { status, packs } }: { opening: OpeningDetail }) {
  if (typeof packs.total !== "number" || packs.total === 0) return null;
  // `total` is without the packs that were taken out.
  const blind = notScanned({ status, packs });
  const closed = (packs.unopened ?? 0) - blind;
  const open = packs.total - closed;
  const all = packs.total + packs.taken_out;
  const stateOf = (index: number) => {
    const started = packs.started.find(({ pack }) => pack === index + 1);
    if (started) return started.status === "in_progress" ? "now" : "done";
    return index >= packs.total! ? "out" : blind > 0 ? "unscanned" : "closed";
  };
  return (
    <>
      <h2>{blind > 0 ? `${countOf(blind, "pack")} opened, not scanned` : closed === 0 ? (packs.taken_out > 0 ? `${countOf(open, "pack")} opened` : "All packs are open") : `${countOf(closed, "pack")} still closed`}</h2>
      {packs.closed_worth && closed > 0 && <p className="small">{closedWorth({ packs }) ? <><b>{closedWorth({ packs })}</b> today</> : "Value today not known"}</p>}
      {all <= MOST_SQUARES ? <div className="sealed-squares" aria-hidden="true">{Array.from({ length: all }, (_, index) => <span key={index} className={`sealed-square--${stateOf(index)}`} />)}</div>
        : <Progress label="Packs opened" done={open} total={packs.total} />}
      {packs.taken_out > 0 && <p className="small">{countOf(packs.taken_out, "pack")} taken out</p>}
    </>
  );
}

function Result({ opening }: { opening: OpeningDetail }) {
  const { result, packs, cost, cards } = opening;
  const pulled = centsOf(result.pulled_value);
  const total = centsOf(cost.total);
  const difference = centsOf(result.difference);
  const cover = centsOf(result.to_cover);
  const isOver = !isRunning(opening);
  const verdict = isWhole(opening) && difference !== null ? difference : null;
  const blind = notScanned(opening);
  const missing = blind > 0 || cards.not_recorded === null || cards.not_recorded > 0 || cards.undecided > 0;
  return (
    <section className="sealed-result" aria-label="Result">
      {verdict !== null && <h2>{verdict > 0 ? "It was worth opening" : verdict < 0 ? "It was not worth opening" : "It came out even"} <Difference cents={verdict} /></h2>}
      {isOver && verdict === null && <Note>No verdict: {blind > 0 ? `${countOf(blind, "pack")} opened, not scanned. Their cards count as unknown, not as worthless.` : missing ? "cards are missing. They count as unknown, not as worthless." : total === null ? "nobody knows what it cost." : "some cards have no price."}</Note>}
      <dl>
        <div><dt>{isOver ? "Pulled" : "Pulled so far"}</dt><dd>{pulled === null ? "Unknown" : euro(pulled)}</dd>{cost.cards_without_price > 0 && <dd>{countOf(cost.cards_without_price, "card")} without a price</dd>}</div>
        {isOver && total !== null && <div><dt>Paid</dt><dd>{euro(total)}</dd></div>}
        {verdict === null && difference !== null && cards.recorded > 0 && (
          <div><dt>{packs.total ? countOf(packs.started.length, "opened pack") : "So far"}</dt><dd><Difference cents={difference} /></dd><dd>at least, {euroOf(result.pulled_value!)} pulled, {euroOf(result.opened_packs_cost!)} paid</dd></div>
        )}
        {!isOver && cover !== null && total !== null && total > 0 && <div><dt>To cover all of it</dt><dd>{cover === 0 ? "Covered" : euro(cover)}</dd>{cover > 0 && <dd>more to pull</dd>}</div>}
      </dl>
      {!isOver && pulled !== null && total !== null && total > 0 && <Progress label="Cost covered" done={Math.min(pulled, total)} total={total} text={`${euro(pulled)} of ${euro(total)}`} />}
      <p className="small">Cards count with their price on {longDate(opening.opened_on)}, the opening day.{!isOver && " The result is final when you finish."}</p>
    </section>
  );
}

function Current({ opening, pack, onEnd }: { opening: OpeningDetail; pack: Pack; onEnd: () => void }) {
  return (
    <section className="sealed-section" aria-label={`Pack ${pack.pack}, in progress`}>
      <div className="sealed-head"><h2>Pack {pack.pack}, in progress</h2><span className="small">{pack.size === null ? countOf(pack.recorded, "card") : `${pack.recorded} of ${pack.size}`}</span><Button small onClick={onEnd}>Pack ends here</Button></div>
      <PackPlaces opening={opening} pack={pack} />
    </section>
  );
}

/** What lies in every copy is ticked off; nobody has to scan it. */
function Contents({ opening, busy, into, onChange, onTick }: { opening: OpeningDetail; busy: boolean; into: Into | undefined; onChange: () => void; onTick: (slots: Record<string, number> | undefined, say: string) => void }) {
  const left = opening.contents.filter(({ quantity, recorded }) => recorded < quantity);
  if (left.length === 0) return null;
  const count = left.reduce((sum, { quantity, recorded }) => sum + quantity - recorded, 0);
  return (
    <section className="sealed-section" aria-label="In every copy">
      <div className="sealed-head"><h2>In every copy</h2><span className="small">{countOf(count, "card")} left</span><Button small busy={busy} onClick={() => onTick(undefined, `Added ${countOf(count, "card")} of ${opening.name}`)}>All are there</Button></div>
      {into && <p className="small">Into {intoText(into)} <Button small look="quiet" onClick={onChange}>Change</Button></p>}
      <List label="In every copy">
        {left.map(({ slot, item, quantity, recorded }) => {
          const label = item.label || item.key;
          return <Row key={slot} title={label} detail={quantity > 1 ? `${recorded} of ${quantity}` : undefined} actions={<Button small busy={busy} onClick={() => onTick({ [slot]: quantity - recorded }, `Added ${label}`)}>Is there<span className="sr">: {label}</span></Button>} />;
        })}
      </List>
    </section>
  );
}

function PackByPack({ opening, onReopen }: { opening: OpeningDetail; onReopen: (pack: number) => void }) {
  const lines = packsOf(opening);
  if (lines.length === 0) return null;
  return (
    <Fold title={<>Pack by pack <small>{countOf(lines.length, "pack")}</small></>} open={!isRunning(opening)}>
      <div className="sealed-packs">
        <List label="Pack by pack">
          {lines.map((line) => {
            const inIt = opening.pulls.filter(({ pack }) => pack === line.pack);
            const [top] = bestFirst(inIt);
            const worth = packWorth(inIt, line.pack);
            const missing = line.size === null ? 0 : Math.max(0, line.size - line.recorded - line.undecided);
            const image = top ? imageOf(top) : null;
            return (
              <Row
                key={line.pack} before={<Thumb picture={image === null ? undefined : cardPicture(image)} />} title={packName(line.pack)} to={`${openingAddress(opening.id)}/cards?pack=${line.pack}`}
                detail={[top && valueOf(top) !== null && pullName(top), line.status === "in_progress" ? `${line.recorded} of ${line.size ?? "?"}` : missing > 0 && `${countOf(missing, "card")} not recorded`, line.undecided > 0 && `${line.undecided} in Review`].filter(Boolean).join(", ")}
                figure={worth.cents === 0 && worth.atLeast ? <small>No price</small> : `${worth.atLeast ? "from " : ""}${euro(worth.cents)}`}
                {...(line.status === "closed" && missing + line.undecided > 0 && isRunning(opening) && { actions: <Button small look="quiet" onClick={() => onReopen(line.pack)}>Continue<span className="sr"> {packName(line.pack)}</span></Button> })}
              />
            );
          })}
        </List>
      </div>
    </Fold>
  );
}

const RULES: Record<OpeningDetail["cost"]["split_rule"], string> = {
  none: "", value: "What lies in every copy and the packs share the cost by their value on the opening day.", cards: "What lies in every copy and the packs share the cost by the number of cards.",
  fullest_pack: "The cards per pack are unknown, so every pack counts like the fullest one.", unknown: "The cards per pack are unknown, so the cost is not shared yet.",
};
function Shared({ opening: { cost } }: { opening: OpeningDetail }) {
  if (cost.total === null) return null;
  const rows = ([
    ["Recorded cards", cost.recorded_cards], ["Closed packs", cost.unopened_packs], ["Packs taken out", cost.taken_packs], ["Cards that were not recorded", cost.not_recorded_cards], ["Not shared yet", cost.not_shared],
  ] as const).filter(([, amount]) => amount !== null && Number(amount) !== 0);
  return (
    <Fold title={<>How the cost is shared <small>{cost.shared_by === "value" ? "by market value" : "equally"}</small></>}>
      <dl className="sealed-shares">
        {rows.map(([label, amount]) => <div key={label}><dt>{label}</dt><dd>{euroOf(amount!)}</dd></div>)}
        <div><dt>Together</dt><dd>{euroOf(cost.total)}</dd></div>
      </dl>
      <p className="small">
        {[
          cost.shared_by === "value" ? "Within a pack, a dearer card carries more of the cost." : "Every card carries the same.", RULES[cost.split_rule],
          cost.estimated_value && `Cards without a price count with ${euroOf(cost.estimated_value)}.`, cost.provisional && "These shares can still change.",
        ].filter(Boolean).join(" ")}
      </p>
    </Fold>
  );
}
