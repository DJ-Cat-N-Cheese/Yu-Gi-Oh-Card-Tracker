import { useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useState } from "react";
import { useNavigate } from "react-router";

import { api, take } from "../../api/client";
import type { components } from "../../api/schema";
import { useChange } from "../../data/change";
import { sayDone } from "../../data/undo";
import { Button } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { TextField } from "../../ui/Field";
import { counted } from "../../ui/Figures";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { List, Row } from "../../ui/Row";
import { Segmented } from "../../ui/Segmented";
import { valueText } from "./data";

type CardPreview = components["schemas"]["CardPreview"];
type SetPreview = components["schemas"]["SetPreview"];
type Kind = "card" | "set";
type Found = { url: string } & ({ kind: "card"; card: CardPreview } | { kind: "set"; set: SetPreview });
const PAGE = /^https:\/\/(www\.)?yugipedia\.com\/wiki\/[^/\s]+$/i;

/** A card or a set that the card database does not have yet, from its page on Yugipedia. `from`: as in the address, `link`,
 *  or `set` to begin with a set. */
export function AddByLink({ from, onClose }: { from: string | undefined; onClose: () => void }) {
  return <Dialog open={from !== undefined} onClose={onClose} title="Add by link" wide><LinkForm start={from === "set" ? "set" : "card"} onClose={onClose} /></Dialog>;
}

function LinkForm({ start, onClose }: { start: Kind; onClose: () => void }) {
  const [kind, setKind] = useState<Kind>(start);
  const [typed, setTyped] = useState("");
  const [checked, setChecked] = useState(false);
  const [found, setFound] = useState<Found>();
  const url = typed.trim();
  const look = useChange<{ kind: Kind; url: string }, Found>({
    send: async ({ kind: wanted, url: page }) => (wanted === "card"
      ? { url: page, kind: "card", card: await take(api.POST("/api/v1/db/import/card/preview", { body: { url: page, language: "en" } })) }
      : { url: page, kind: "set", set: await take(api.POST("/api/v1/db/import/set/preview", { body: { url: page } })) }),
    refreshes: [],
    onSaved: (output) => output && setFound(output),
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    setChecked(true);
    if (PAGE.test(url)) look.run({ kind, url });
  };
  const change = (next: () => void) => {
    next();
    setFound(undefined);
  };
  const isCurrent = found && found.url === url && found.kind === kind;
  return (
    <div className="catalog-form">
      <form className="catalog-form" onSubmit={submit}>
        <Segmented label="What" value={kind} onChange={(next) => change(() => setKind(next))} options={[{ value: "card", label: "Card" }, { value: "set", label: "Set" }]} />
        <TextField label="Yugipedia page" type="url" inputMode="url" placeholder="https://yugipedia.com/wiki/Dark_Magician" value={typed} error={checked && !PAGE.test(url) ? "Enter a link such as https://yugipedia.com/wiki/Dark_Magician" : undefined} onChange={({ target }) => change(() => setTyped(target.value))} />
        <NotSavedNote change={look} />
        {!isCurrent && <div className="actions"><Button onClick={onClose}>Cancel</Button><Button look="main" type="submit" busy={look.busy}>Look</Button></div>}
      </form>
      {isCurrent && (found.kind === "card" ? <CardFound key={url} url={url} card={found.card} onClose={onClose} /> : <SetFound key={url} url={url} set={found.set} onClose={onClose} />)}
    </div>
  );
}

const value = (name: string, number: number | null | undefined) => valueText(number) && `${name} ${valueText(number)}`;

function CardFound({ url, card, onClose }: { url: string; card: CardPreview; onClose: () => void }) {
  const client = useQueryClient();
  const navigate = useNavigate();
  const fresh = card.printings.filter(({ is_known }) => !is_known);
  const [left, setLeft] = useState<ReadonlySet<number>>(new Set());
  const chosen = fresh.filter((_, at) => !left.has(at));
  const add = useChange({
    send: (printings: { set_code: string; set_rarity: string }[], once) => take(api.POST("/api/v1/db/import/card", { body: { url, language: "en", printings }, headers: once })),
    refreshes: ["app"],
    onSaved: (saved) => {
      sayDone(client, `${card.name} ${typeof card.card_id === "number" ? "saved" : "added"}`, { undo_id: saved?.undo_id ?? null });
      onClose();
      void navigate(`/catalog?${new URLSearchParams({ view: "cards", q: card.name })}`);
    },
  });
  const values = [card.attribute, card.race, value("Level", card.level), value("Link", card.linkval), value("ATK", card.atk), value("DEF", card.defense)].filter(Boolean).join(" · ");
  const isKnown = typeof card.card_id === "number";
  const isNothing = isKnown && fresh.length === 0;
  return (
    <>
      <div className="catalog-preview">
        <h3>{card.name}</h3>
        <p className="small">{[card.type, values].filter(Boolean).join(" · ")}</p>
        <p className="catalog-text">{card.desc}</p>
      </div>
      {isNothing ? <p>The card database has all of it already.</p> : isKnown && <p className="small">This card is there already. Only what is missing is added.</p>}
      {fresh.length > 0 && (
        <List label="New printings">
          {fresh.map(({ set_code, set_name, set_rarity }, at) => (
            <Row
              key={`${set_code}${set_rarity}${at}`}
              title={set_code}
              detail={[set_rarity, set_name].filter(Boolean).join(", ")}
              select={{ name: `${set_code}, ${set_rarity}`, checked: !left.has(at), onChange: (isOn) => setLeft(new Set(isOn ? [...left].filter((one) => one !== at) : [...left, at])) }}
            />
          ))}
        </List>
      )}
      <NotSavedNote change={add} />
      <div className="actions">
        <Button onClick={onClose}>{isNothing ? "Close" : "Cancel"}</Button>
        {!isNothing && <Button look="main" busy={add.busy} onClick={() => add.run(chosen.map(({ set_code, set_rarity }) => ({ set_code, set_rarity })))}>{isKnown ? `Add ${counted(chosen.length, "printing")}` : `Add card with ${counted(chosen.length, "printing")}`}</Button>}
      </div>
    </>
  );
}

function SetFound({ url, set, onClose }: { url: string; set: SetPreview; onClose: () => void }) {
  const client = useQueryClient();
  const add = useChange({
    send: (_: null, once) => take(api.POST("/api/v1/db/import/set", { body: { url }, headers: once })),
    refreshes: ["app"],
    onSaved: (saved) => {
      sayDone(client, `${set.name} added`, { undo_id: saved?.undo_id ?? null });
      onClose();
    },
  });
  const fresh = set.cards.filter(({ is_known }) => !is_known);
  const cards = new Set(fresh.filter(({ is_new_card }) => is_new_card).map(({ name }) => name)).size;
  return (
    <>
      <div className="catalog-preview">
        <h3>{set.name}</h3>
        <p className="small">{[set.code, set.date, `${counted(fresh.length, "printing")} to add`, cards > 0 && `${counted(cards, "card")} new`].filter(Boolean).join(" · ")}</p>
      </div>
      {fresh.length === 0 ? <p>{set.cards.length === 0 ? "This page lists no cards." : "The card database has all of it already."}</p> : (
        <div className="catalog-deletions">
          <List label="New printings">{fresh.map(({ set_code, name, set_rarity, is_new_card }, at) => <Row key={`${set_code}${at}`} title={name} detail={`${set_code}, ${set_rarity}`} state={is_new_card ? "new" : undefined} />)}</List>
        </div>
      )}
      {fresh.length > 0 && set.released === "announced" && <Note kind="warn">This set is not released yet. Its cards and rarities may still change, and you would have to correct them by hand.</Note>}
      <NotSavedNote change={add} />
      <div className="actions">
        <Button onClick={onClose}>{fresh.length === 0 ? "Close" : "Cancel"}</Button>
        {fresh.length > 0 && <Button look="main" busy={add.busy} onClick={() => add.run(null)}>Add {counted(fresh.length, "printing")}</Button>}
      </div>
    </>
  );
}
