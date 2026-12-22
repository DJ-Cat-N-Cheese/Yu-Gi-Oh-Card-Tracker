import "./sealed.css";

import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { useParams } from "react-router";

import { api, take } from "../../api/client";
import { messageOf } from "../../api/errors";
import { cardAddress, cardPicture } from "../../data/addresses";
import { centsOf, imageOf, type OpeningDetail, openingAddress, openingQuery, packWorth, type Pull, useLedgerChange, useOpeningNews } from "../../data/openings";
import { Button, ButtonLink } from "../../ui/Button";
import { Select } from "../../ui/Field";
import { LoadingRows } from "../../ui/Loading";
import { MenuButton } from "../../ui/Menu";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Empty, Page } from "../../ui/Page";
import { Price } from "../../ui/Price";
import { List, Row, Thumb } from "../../ui/Row";
import { SelectionBar } from "../../ui/SelectionBar";
import { useAddress } from "../../ui/useAddress";
import { ChangePull, MovePulls } from "./PullDialogs";
import { useMovePulls } from "./useOpening";
import { cardOf, codeOf, countOf, dayPrice, euro, packName, packsOf, pullName, rarityNameOf } from "./words";

/** Every recorded card, by pack: to look for one, and to put right what the scan got wrong. */
export function Component() {
  const { openingId = "" } = useParams();
  const { data, error, refetch } = useQuery(openingQuery(openingId));
  useOpeningNews();
  if (data) return <Cards key={data.id} opening={data} />;
  return (
    <Page title="Pulled cards">
      {error ? <Note kind="bad" action={<Button small onClick={() => void refetch()}>Try again</Button>}>{messageOf(error)}</Note> : <LoadingRows count={6} label="Loading the cards" />}
    </Page>
  );
}

function Cards({ opening }: { opening: OpeningDetail }) {
  const [params, setParams] = useAddress();
  const [ticked, setTicked] = useState<ReadonlySet<string>>(new Set());
  const [open, setOpen] = useState<{ is: "move" | "change"; pulls: Pull[] }>();
  const wanted = params.get("pack");
  const packs = packsOf(opening).filter(({ recorded }) => recorded > 0);
  const one = packs.find(({ pack }) => `${pack}` === wanted);
  const chosen = opening.pulls.filter(({ id }) => ticked.has(id));
  const clear = () => setTicked(new Set());
  const close = () => setOpen(undefined);
  const remove = useLedgerChange(({ id }: Pull, key) => take(api.POST("/api/v1/openings/cards/take-out", { body: { card: id }, headers: key })), (pull) => `Removed ${pullName(pull)}`);
  const release = useMovePulls(clear);
  const letGo = (pulls: readonly Pull[]) => release.run({ cards: pulls.map(({ id }) => id), opening: null, say: `${pulls.length === 1 ? pullName(pulls[0]!) : countOf(pulls.length, "card")}: not from ${opening.name}` });
  const flip = (id: string, on: boolean) => setTicked((before) => {
    const next = new Set(before);
    if (on) next.add(id);
    else next.delete(id);
    return next;
  });
  return (
    <Page title={`Cards of ${opening.name}`} intro={`${countOf(opening.pulls.length, "card")} recorded`} actions={<ButtonLink to={openingAddress(opening.id)}>Result</ButtonLink>}>
      <NotSavedNote change={remove} />
      <NotSavedNote change={release} />
      {packs.length > 1 && (
        <div className="sealed-choice">
          <Select label="Show" value={one ? `${one.pack}` : ""} onChange={({ target }) => setParams(target.value ? { pack: target.value } : {}, { replace: true })}>
            <option value="">All packs</option>
            {packs.map(({ pack }) => <option key={pack} value={pack}>{packName(pack)}</option>)}
          </Select>
        </div>
      )}
      {packs.length === 0 && <Empty icon="cards" title="No cards recorded yet" />}
      {(one ? [one] : packs).map(({ pack, recorded, size }) => {
        const inIt = opening.pulls.filter((pull) => pull.pack === pack);
        const worth = packWorth(inIt, pack);
        return (
          <section key={pack} className="sealed-section" aria-label={packName(pack)}>
            <div className="sealed-head"><h2>{packName(pack)}</h2><span className="small">{size === null ? countOf(recorded, "card") : `${recorded} of ${size}`}, {worth.cents === 0 && worth.atLeast ? "no price" : `${worth.atLeast ? "from " : ""}${euro(worth.cents)}`}</span></div>
            <List label={`Cards of ${packName(pack).toLowerCase()}`}>
              {inIt.map((pull) => {
                const name = pullName(pull);
                const image = imageOf(pull);
                const card = cardOf(pull);
                return (
                  <Row
                    key={pull.id} before={<Thumb picture={image === null ? undefined : cardPicture(image)} />} title={name}
                    detail={[codeOf(pull), rarityNameOf(pull), pull.sold && "sold or gone", pull.cost && `cost ${euro(centsOf(pull.cost)!)}`].filter(Boolean).join(", ")}
                    select={{ name, checked: ticked.has(pull.id), onChange: (on) => flip(pull.id, on) }} figure={<Price price={dayPrice(pull)} />}
                    {...(card !== null && { to: cardAddress(card, { code: codeOf(pull), rarity: rarityNameOf(pull), image: image ?? undefined }) })}
                    actions={
                      <MenuButton
                        label={`Change ${name}`}
                        entries={[
                          { label: "Wrong printing or value", icon: "edit", onSelect: () => setOpen({ is: "change", pulls: [pull] }) },
                          { label: "Another pack or product", icon: "sealed", onSelect: () => setOpen({ is: "move", pulls: [pull] }) },
                          { label: "Not from this product", hint: "Stays in your collection", icon: "cards", onSelect: () => letGo([pull]) },
                          ...(pull.source_ref ? ["line" as const, { label: "Remove", hint: "Scanned twice, for example", icon: "trash" as const, danger: true, onSelect: () => remove.run(pull) }] : []),
                        ]}
                      />
                    }
                  />
                );
              })}
            </List>
          </section>
        );
      })}
      <SelectionBar count={chosen.length} onClear={clear}>
        <Button onClick={() => setOpen({ is: "move", pulls: chosen })}>Move</Button>
        <Button busy={release.busy} onClick={() => letGo(chosen)}>Not from this product</Button>
      </SelectionBar>
      <MovePulls open={open?.is === "move"} pulls={open?.pulls} from={opening} onClose={close} onMoved={() => { close(); clear(); }} />
      <ChangePull open={open?.is === "change"} pull={open?.pulls[0]} onClose={close} />
    </Page>
  );
}
