import { type FormEvent, useState } from "react";

import { Button } from "../../ui/Button";
import { TextField } from "../../ui/Field";
import { Fold } from "../../ui/Fold";
import { Segmented } from "../../ui/Segmented";
import { type Action, bottomOf, type Duel, otherOf, PHASES, readable, type Side, type View } from "./duel";

type Act = (action: Action) => void;

export const VIEWS: readonly { value: View; label: string; hint: string }[] = [
  { value: "both", label: "Both hands visible", hint: "For trying things out" },
  { value: "p1", label: "Play as player 1", hint: "The other hand is hidden" },
  { value: "p2", label: "Play as player 2", hint: "The board is turned, the other hand is hidden" },
];
export const KEYS: readonly [string, string][] = [
  ["Space", "Next phase"], ["D", "Draw"], ["Z", "Undo"], ["Y", "Redo"], ["P", "Attack or defence"], ["F", "Turn over"], ["G", "To the graveyard"], ["B", "Banish"], ["H", "To the hand"], ["Esc", "Stop choosing"],
];

/** Everything that is not about one card. Beside the board, and in a window on a phone. */
export function Controls({ duel, act, onStartOver, onSetup }: { duel: Duel; act: Act; onStartOver: () => void; onSetup: () => void }) {
  const [other, setOther] = useState(false);
  const bottom = bottomOf(duel);
  const player = other && duel.p2.deck_name !== null ? otherOf(bottom) : bottom;
  return (
    <div className="playtest-controls">
      <Segmented label="Phase" value={duel.phase} options={PHASES} onChange={(phase) => act({ action: "set_phase", phase })} />
      <div className="playtest-next">
        <Button look="main" onClick={() => act({ action: "next_phase" })}>Next phase <kbd aria-hidden="true">Space</kbd></Button>
        <Button onClick={() => act({ action: "next_turn" })}>End turn</Button>
      </div>
      <div className="playtest-side">
        {duel.p2.deck_name !== null && (
          <Segmented label="For which side" value={other ? "other" : "you"} options={[{ value: "you", label: "Your side" }, { value: "other", label: "Other side" }]} onChange={(value) => setOther(value === "other")} />
        )}
        <LifePoints key={player} duel={duel} player={player} act={act} />
        <div className="playtest-chips">
          <Button small onClick={() => act({ action: "draw", player, count: 1 })}>Draw</Button>
          <Button small onClick={() => act({ action: "shuffle", player })}>Shuffle</Button>
          <Button small onClick={() => act({ action: "new_hand", player, size: 5 })}>New hand</Button>
          <Button small onClick={() => act({ action: "spawn_token", player, name: "Token", atk: 0, defense: 0 })}>Token</Button>
        </div>
      </div>
      <div className="playtest-chips">
        <Button small onClick={() => act({ action: "flip_coin" })}>Coin</Button>
        <Button small onClick={() => act({ action: "roll_die" })}>Die</Button>
        <Button small disabled={!duel.can_undo} onClick={() => act({ action: "undo" })}>Undo</Button>
        <Button small disabled={!duel.can_redo} onClick={() => act({ action: "redo" })}>Redo</Button>
      </div>
      <div>
        <Fold title={<>Log <small>{duel.log.length} {duel.log.length === 1 ? "entry" : "entries"}</small></>}>
          <Log duel={duel} />
          {duel.log.length > 0 && <Button look="danger" small onClick={() => act({ action: "clear_log" })}>Clear log</Button>}
        </Fold>
        <Fold title={<>Setup and keys <small>view, shuffle number</small></>}>
          <div className="playtest-setup">
            <fieldset className="radios">
              <legend>View</legend>
              {VIEWS.map(({ value, label }) => (
                <label key={value} className="check"><input type="radio" name="playtest-view" checked={duel.view === value} onChange={() => act({ action: "set_view", view: value })} /><i /><span>{label}</span></label>
              ))}
            </fieldset>
            <p className="small">Shuffle number <b>{duel.seed}</b>. A new game with it has the same order.</p>
            <dl className="playtest-keys">{KEYS.map(([key, what]) => <div key={key}><dt><kbd>{key}</kbd></dt><dd>{what}</dd></div>)}</dl>
            <div className="playtest-chips"><Button small onClick={onSetup}>New game</Button><Button small look="danger" onClick={onStartOver}>Start over</Button></div>
          </div>
        </Fold>
      </div>
    </div>
  );
}

function Log({ duel }: { duel: Duel }) {
  if (duel.log.length === 0) return <p className="small">Nothing yet</p>;
  return (
    <ol className="playtest-log">
      {duel.log.map((entry, at) => (
        // oxlint-disable-next-line react/no-array-index-key -- counted from the oldest, so a new entry moves no other
        <li key={duel.log.length - at}>{readable(entry.text)} <small>Turn {entry.turn}, {PHASES.find(({ value }) => value === entry.phase)!.name.toLowerCase()}</small></li>
      ))}
    </ol>
  );
}

const LP = /^\d{1,6}$/;

/** An amount, and what happens with it. Enter takes it away, which is what mostly happens. */
export function LifePoints({ duel, player, act }: { duel: Duel; player: Side; act: Act }) {
  const [amount, setAmount] = useState("");
  const [error, setError] = useState<string>();
  const change = (sign: 1 | -1) => {
    if (!LP.test(amount.trim()) || Number(amount) === 0) return setError("Enter a number, for example 1500.");
    act({ action: "adjust_lp", player, mode: "delta", amount: sign * Number(amount) });
    setAmount("");
  };
  const submit = (event: FormEvent) => {
    event.preventDefault();
    change(-1);
  };
  return (
    <form className="playtest-lp" noValidate onSubmit={submit}>
      <TextField
        label={`Life points, ${duel[player].lp} now`}
        inputMode="numeric"
        autoComplete="off"
        maxLength={6}
        value={amount}
        error={error}
        onChange={(event) => {
          setAmount(event.target.value);
          setError(undefined);
        }}
      />
      <div>
        <Button type="submit" aria-label="Take away" data-tip="Take away">−</Button>
        <Button aria-label="Add" data-tip="Add" onClick={() => change(1)}>+</Button>
        <Button aria-label="Halve" data-tip="Halve" onClick={() => act({ action: "adjust_lp", player, mode: "halve", amount: 0 })}>½</Button>
      </div>
    </form>
  );
}
