import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router";

import { api, take } from "../../api/client";
import { ApiError } from "../../api/errors";
import { money } from "../../data/money";
import { besides, isRunning, openingAddress, type OpeningDetail, openingQuery, openingsQuery, ownPicture, packWorth, step, useLedgerChange, useOpeningNews, useScanInto, useSayFrom } from "../../data/openings";
import { cardsOf, type Item, mine, type ScanSession } from "../../data/scan";
import { Button, ButtonLink } from "../../ui/Button";
import { EndPackDialog } from "../../ui/EndPack";
import { Link } from "../../ui/Link";
import { MenuButton, type MenuEntry } from "../../ui/Menu";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { PackPlaces } from "../../ui/PackPlaces";
import { ProductPicture } from "../../ui/ProductPicture";
import { say } from "../../ui/say";
import { useKeys } from "../../ui/useKeys";
import { seen, type SettingsChange } from "./data";

const packsOf = (count: number): string => `${count.toLocaleString("en-US")} ${count === 1 ? "pack" : "packs"}`;

/** The opened product that cards are scanned into, with the pack in progress. */
export function ProductPanel({ session, items, onSettings }: { session: ScanSession; items: readonly Item[]; onSettings: (change: SettingsChange) => void }) {
  useOpeningNews();
  const { data: openings } = useQuery(openingsQuery);
  const { scanning_into: id, still_closed: closed } = session.products;
  const { data: opening } = useQuery({ ...openingQuery(id ?? ""), enabled: id !== null });
  const into = useScanInto();
  const running = openings?.filter(isRunning) ?? [];
  const choices: MenuEntry[] = [
    ...running.map(({ id: one, name }) => ({ label: name, checked: one === id, onSelect: () => into.run(one) })),
    "line", { label: "No product", hint: "Other cards in between", checked: id === null, onSelect: () => into.run(null) }, { label: "Sealed products", icon: "sealed", to: "/sealed" },
  ];
  return (
    <>
      <NotSavedNote change={into} />
      {id !== null && opening ? <Into key={opening.id} opening={opening} choices={choices} />
        : running.length > 0 && id === null && <div className="scan-into scan-into--none"><p>Not into an opened product</p><MenuButton label="Choose what you scan into" small entries={choices}>Choose</MenuButton></div>}
      <DidYouOpen now={closed[0]} items={items} onNo={({ product_id: product }) => onSettings({ not_from: [...session.settings.not_from, product] })} />
    </>
  );
}

function Into({ opening, choices }: { opening: OpeningDetail; choices: MenuEntry[] }) {
  const go = useNavigate();
  const [ending, setEnding] = useState(false);
  const { packs, name, id } = opening;
  const now = packs.started.find(({ pack, status }) => pack === packs.current && status === "in_progress");
  const recorded = now?.recorded ?? 0;
  const size = now?.size ?? packs.cards_per_pack;
  const isDone = packs.current === null;
  // Says once when a pack is full; one that was full before the page opened is no news.
  const before = useRef(packs.current);
  useEffect(() => {
    const last = before.current;
    before.current = packs.current;
    const full = packs.started.find(({ pack }) => pack === last);
    if (last === null || last === packs.current || full?.status !== "full") return;
    const waiting = full.undecided;
    const { cents, atLeast } = packWorth(opening.pulls, last);
    const worth = atLeast && cents === 0 ? "" : `, ${atLeast ? "at least " : ""}${money(cents / 100)}`;
    if (waiting > 0) {
      const next = packs.current === null ? "" : ` Pack ${packs.current} starts.`;
      say(`Pack ${last} done${worth && `${worth} so far`}. ${cardsOf(waiting)} ${waiting === 1 ? "waits" : "wait"} in Review.${next}`, { action: { label: "Review", run: () => void go("/review") } });
    } else if (packs.current === null) say(`Pack ${last} done${worth}. That was the last one.`, { action: { label: "See the result", run: () => void go(openingAddress(id)) } });
    else say(`Pack ${last} done${worth}. Pack ${packs.current} starts.`, { brief: true });
  }, [go, id, opening.pulls, packs]);
  useKeys({ e: now ? () => setEnding(true) : undefined });
  return (
    <section className="scan-into" aria-label="Scanning into">
      <ProductPicture own={ownPicture(opening)} codes={opening.set_codes} name={name} />
      <div>
        <h2>{name}</h2>
        <p>{isDone ? "All packs are recorded" : [`Pack ${packs.current}`, typeof packs.unopened === "number" && `${packsOf(packs.unopened)} closed`].filter(Boolean).join(", ")}</p>
        {opening.cards.undecided > 0 && <p><Link to="/review">{cardsOf(opening.cards.undecided)} in Review</Link></p>}
      </div>
      {packs.current !== null && <PackPlaces opening={opening} pack={{ pack: packs.current, size }} />}
      <div className="scan-into-buttons">
        {!isDone && <b>{recorded}{size !== null && ` of ${size}`}</b>}
        <MenuButton label="Change what you scan into" small entries={choices}>Change</MenuButton>
        {isDone ? <ButtonLink small look="main" to={openingAddress(id)}>See the result</ButtonLink> : <Button small disabled={!now} onClick={() => setEnding(true)}>Pack ends here <kbd>E</kbd></Button>}
      </div>
      <EndPackDialog open={ending} opening={opening} pack={now} onClose={() => setEnding(false)} />
    </section>
  );
}

type Closed = ScanSession["products"]["still_closed"][number];
/** Cards came that lie in a product which is still marked as closed. Asked once; "No" is remembered for this session. */
function DidYouOpen({ now, items, onNo }: { now: Closed | undefined; items: readonly Item[]; onNo: (closed: Closed) => void }) {
  const go = useNavigate();
  // While nobody knows whether it was opened, the question stays about this copy. The list has moved on to the next one by then.
  const [asked, setAsked] = useState<Closed>();
  const open = useLedgerChange(
    async ({ product_id, lot_id, cards }: Closed & { cards: readonly Item[] }, key) => {
      const saved = await take(api.POST("/api/v1/openings", { body: { product_id, lot_id, remember: true, allow_unknown: false, method: "value" }, headers: step(key, "open") }));
      const body = { opening_id: saved.opening.id };
      const missing = [
        ...await besides(take(api.PUT("/api/v1/openings/scan-target", { body, headers: step(key, "scan") })), "It is open, but cards are not scanned into it yet."),
        ...(cards.length > 0 ? await besides(take(api.POST("/api/v1/scan/items/product", { body: { ...body, items: seen(cards) }, headers: mine(step(key, "cards")) })), "It is open, but the scanned cards are not in it yet.") : []),
      ];
      return { ...saved, warnings: [...saved.warnings, ...missing] };
    },
    ({ name }) => `Opened ${name}`,
  );
  const isUnknown = open.problem?.saved === "unknown";
  const isHeld = asked !== undefined && (open.busy || isUnknown);
  const closed = isHeld ? asked : now;
  const yes = () => {
    if (isUnknown) return open.again();
    if (!closed) return;
    setAsked(closed);
    open.run({ ...closed, cards: items.filter(({ id }) => closed.item_ids.includes(id)) });
  };
  if (!closed) return <NotSavedNote change={open} />;
  const needs = asked?.product_id === closed.product_id && open.problem?.error instanceof ApiError && open.problem.error.code === "missing_values";
  if (needs) return <Note kind="warn" action={<Button small onClick={() => void go(`/sealed?open=${encodeURIComponent(closed.product_id)}`)}>Say it</Button>}>First say how many packs and cards are in {closed.name}.</Note>;
  return (
    <>
      <NotSavedNote change={open} />
      <Note action={<span className="scan-choice"><Button small busy={open.busy} onClick={yes}>Yes</Button><Button small disabled={isHeld} onClick={() => onNo(closed)}>No</Button></span>}>
        <b>Did you open {closed.name}?</b> {cardsOf(closed.item_ids.length)} could be from it.
      </Note>
    </>
  );
}

/** The card that was just read, taken out of the opened product again: one press, right at the picture. */
export function NotFromHere({ item }: { item: Item }) {
  const from = useSayFrom(() => undefined);
  if (!item.product) return null;
  return <Button small busy={from.busy} onClick={() => from.run({ items: [item], opening: null, name: "not from a product" })}>Not from this box</Button>;
}
