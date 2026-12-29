import { useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useMemo, useState } from "react";
import { useNavigate } from "react-router";

import { api, take } from "../../api/client";
import { ApiError } from "../../api/errors";
import { setAddress } from "../../data/addresses";
import { useChange } from "../../data/change";
import { type CardSet, type Library, rarityName } from "../../data/library";
import { longDate } from "../../data/money";
import { dayOfSet } from "../../data/query/sets";
import { isCardNumber } from "../../data/setCodes";
import { sayDone } from "../../data/undo";
import { Button, ButtonLink } from "../../ui/Button";
import { Combobox } from "../../ui/Combobox";
import { Dialog } from "../../ui/Dialog";
import { Select, TextField } from "../../ui/Field";
import { counted } from "../../ui/Figures";
import { Fold } from "../../ui/Fold";
import { Icon } from "../../ui/Icon";
import { Note } from "../../ui/Note";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Thumb } from "../../ui/Row";
import { type SetTask, SetWindow } from "../../ui/SetWindows";
import { notASetCode } from "./data";

interface Props {
  library: Library;
  id: string;
  to: (open: { set?: string }) => string;
}

/** Changes that concern every printing with the code of a set. */
export function SetEditor({ library, id, to }: Props) {
  const set = library.sets.find((one) => one.id === id);
  return set ? <Editor library={library} set={set} to={to} /> : <Note>This set is not there any more.</Note>;
}

function Editor({ library, set, to }: Omit<Props, "id"> & { set: CardSet }) {
  const navigate = useNavigate();
  const { code } = set;
  const { printings, cards, example } = useMemo(() => {
    const prefix = `${code}-`.toUpperCase();
    const found = library.printings.code.flatMap((one, printing) => (printing < library.printings.listed && one.toUpperCase().startsWith(prefix) ? [printing] : []));
    return { printings: found.length, cards: new Set(found.map((printing) => library.printings.card[printing]!)).size, example: found[0] === undefined ? undefined : library.printings.code[found[0]]! };
  }, [library, code]);
  const [task, setTask] = useState<SetTask>();
  const day = dayOfSet(set);
  const shared = library.sets.filter((one) => one.code === set.code).length;
  const about = { library, code: set.code, printings, cards };
  return (
    <>
      <div className="catalog-head catalog-head--set">
        <Thumb picture={set.picture ?? undefined} icon="sets" />
        <div>
          <h2>{set.name}</h2>
          <p>{set.code} · {counted(cards, "card")} · {counted(printings, "printing")}</p>
          {day && <p className="small">{longDate(day)}</p>}
          <ButtonLink look="quiet" small to={setAddress(set.id)}>Set page<Icon name="forward" /></ButtonLink>
        </div>
      </div>
      {code !== "" && (
        <div className="catalog-actions">
          <Button onClick={() => setTask("data")}>Name and date</Button>
          <Button onClick={() => setTask("picture")}>Picture</Button>
        </div>
      )}
      <SetWindow task={task} set={set} onClose={() => setTask(undefined)} onRenamed={(now) => set.id !== code && void navigate(to({ set: `${now.code}:${now.name}` }), { replace: true, preventScrollReset: true })} />
      {shared > 1 && <Note>{shared} sets have the code {set.code}. What follows applies to all of them.</Note>}
      <CodeForm {...about} example={example} onRenamed={() => to({})} />
      <div className="catalog-folds">
        <Fold title="Add a printing"><AddPrinting {...about} /></Fold>
        <Fold title="Add a rarity to every card"><AddRarity {...about} /></Fold>
        <Fold title={`Printings (${printings})`}>
          <ButtonLink to={`/catalog?${new URLSearchParams({ sets: set.id, sort: "set_code" })}`}>Show them<Icon name="forward" /></ButtonLink>
        </Fold>
      </div>
      <DeleteSet {...about} name={set.name} gone={to({})} />
    </>
  );
}

interface About {
  library: Library;
  code: string;
  printings: number;
  cards: number;
}

function CodeForm({ library, code, printings, example, onRenamed }: About & { example: string | undefined; onRenamed: () => string }) {
  const client = useQueryClient();
  const navigate = useNavigate();
  const [typed, setTyped] = useState(code);
  const [checked, setChecked] = useState(false);
  const next = typed.trim();
  const wrong = next === "" ? "Enter the set code." : next.includes("-") ? "Only what stands before the dash, such as LOB." : notASetCode(next);
  const taken = next.toUpperCase() !== code.toUpperCase() && library.sets.some((one) => one.code.toUpperCase() === next.toUpperCase());
  const save = useChange({
    send: (body: { new_prefix: string }, once) => take(api.POST("/api/v1/db/sets/{prefix}/rename", { params: { path: { prefix: code } }, body, headers: once })),
    refreshes: ["app"],
    onSaved: (saved, { new_prefix }) => {
      sayDone(client, `${code} is now ${new_prefix}`, { undo_id: saved?.undo_id ?? null });
      void navigate(onRenamed(), { replace: true, preventScrollReset: true });
    },
  });
  const { error } = save.problem ?? {};
  const refused = error instanceof ApiError && error.field === "new_prefix" ? error.message : undefined;
  const submit = (event: FormEvent) => {
    event.preventDefault();
    setChecked(true);
    if (!wrong && next !== code) save.run({ new_prefix: next });
  };
  return (
    <form className="catalog-form" onSubmit={submit}>
      <TextField
        label="Set code"
        value={typed}
        autoCapitalize="characters"
        autoComplete="off"
        spellCheck={false}
        error={refused ?? (checked ? wrong : undefined)}
        hint={next !== code && !wrong ? `${example ? `${example} becomes ${next}${example.slice(code.length)}` : "Changes every printing"}, ${counted(printings, "printing")} in all${taken ? `. ${next} exists already` : ""}. Copies of these printings show the new code.` : undefined}
        onChange={({ target }) => {
          setTyped(target.value);
          if (refused) save.dismiss();
        }}
      />
      {!refused && <NotSavedNote change={save} />}
      <div className="catalog-actions"><Button look="main" type="submit" busy={save.busy} disabled={next === code || printings === 0}>Save</Button></div>
    </form>
  );
}

function RarityChoice({ library, value, onChange, error }: { library: Library; value: string; onChange: (rarity: string) => void; error?: string | undefined }) {
  return (
    <Select label="Rarity" value={value} error={error} onChange={({ target }) => onChange(target.value)}>
      <option value="">Choose</option>
      {library.rarities.filter(({ known }) => known).map((rarity) => <option key={rarity.label} value={rarity.label}>{rarityName(rarity)}</option>)}
    </Select>
  );
}

function AddPrinting({ library, code }: About) {
  const client = useQueryClient();
  const [card, setCard] = useState<string | null>(null);
  const [number, setNumber] = useState("");
  const [rarity, setRarity] = useState("");
  const [checked, setChecked] = useState(false);
  const options = useMemo(() => library.cards.id.map((id, at) => ({ value: `${id}`, label: library.cards.name[at]! })).toSorted((a, b) => a.label.localeCompare(b.label, "en")), [library]);
  const whole = number.trim().toUpperCase();
  const bare = whole.startsWith(`${code.toUpperCase()}-`) ? whole.slice(code.length + 1) : whole; // somebody may type the whole code
  const wrong = bare === "" ? "Enter the number." : !isCardNumber(bare) ? "Enter the number as it is printed, for example EN001" : notASetCode(`${code}-${bare}`);
  const add = useChange({
    send: ({ card: id, ...body }: { card: number; set_code: string; set_rarity: string }, once) => take(api.POST("/api/v1/db/cards/{card_id}/variants", { params: { path: { card_id: id } }, body, headers: once })),
    refreshes: ["app"],
    onSaved: (saved, { set_code }) => {
      setCard(null);
      setNumber("");
      setChecked(false);
      sayDone(client, `${set_code} added`, { undo_id: saved?.undo_id ?? null });
    },
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    setChecked(true);
    if (card !== null && !wrong && rarity !== "") add.run({ card: Number(card), set_code: `${code}-${bare}`, set_rarity: rarity });
  };
  return (
    <form className="catalog-form" onSubmit={submit}>
      <div className="catalog-fields">
        <div>
          <Combobox label="Card" options={options} value={card} onChange={setCard} placeholder="Type a name" />
          {checked && card === null && <p className="catalog-missing" role="alert">Choose a card.</p>}
        </div>
        <TextField label="Number" placeholder="EN001" autoCapitalize="characters" autoComplete="off" spellCheck={false} value={number} hint={bare ? `${code}-${bare}` : undefined} error={checked ? wrong : undefined} onChange={({ target }) => setNumber(target.value)} />
        <RarityChoice library={library} value={rarity} onChange={setRarity} error={checked && !rarity ? "Choose a rarity." : undefined} />
      </div>
      <NotSavedNote change={add} />
      <div className="catalog-actions"><Button look="main" type="submit" busy={add.busy}>Add printing</Button></div>
    </form>
  );
}

function AddRarity({ library, code, cards }: About) {
  const client = useQueryClient();
  const [rarity, setRarity] = useState("");
  const add = useChange({
    send: (body: { rarity: string }, once) => take(api.POST("/api/v1/db/sets/{prefix}/rarities", { params: { path: { prefix: code } }, body, headers: once })),
    refreshes: ["app"],
    onSaved: (saved, { rarity: name }) => sayDone(client, !saved ? `${name} added` : saved.count === 0 ? `Every card has ${name} already` : `${name} added to ${counted(saved.count, "card")}`, { undo_id: saved?.undo_id ?? null }),
  });
  return (
    <div className="catalog-form">
      <RarityChoice library={library} value={rarity} onChange={setRarity} />
      <p className="small">Cards that have it already stay as they are.</p>
      <NotSavedNote change={add} />
      <div className="catalog-actions"><Button look="main" busy={add.busy} disabled={rarity === ""} onClick={() => add.run({ rarity })}>Add to {counted(cards, "card")}</Button></div>
    </div>
  );
}

function DeleteSet({ code, name, printings, gone }: About & { name: string; gone: string }) {
  const client = useQueryClient();
  const navigate = useNavigate();
  const [asking, setAsking] = useState(false);
  const remove = useChange({
    send: (_: null, once) => take(api.DELETE("/api/v1/db/sets/{prefix}", { params: { path: { prefix: code } }, headers: once })),
    refreshes: ["app"],
    onSaved: (saved) => {
      setAsking(false);
      sayDone(client, `${name} deleted`, { undo_id: saved?.undo_id ?? null });
      void navigate(gone, { replace: true, preventScrollReset: true });
    },
  });
  return (
    <div className="catalog-delete">
      <Button look="danger" disabled={printings === 0} onClick={() => setAsking(true)}>Delete set</Button>
      <Dialog
        open={asking}
        onClose={() => setAsking(false)}
        title={`Delete ${name}?`}
        actions={<><Button onClick={() => setAsking(false)}>Cancel</Button><Button look="confirm" busy={remove.busy} onClick={() => remove.run(null)}>Delete set</Button></>}
      >
        <NotSavedNote change={remove} />
        <p>{counted(printings, "printing")} with the code {code}. Cards without another printing go too. Copies in your collections stay.</p>
      </Dialog>
    </div>
  );
}
