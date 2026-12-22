import { useEffect, useEffectEvent, useRef, useState, useSyncExternalStore } from "react";

import type { Library } from "../../data/library";
import { useClosesOnBack } from "../../ui/back";
import { Button, IconButton } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { Board, type Drop } from "../../ui/dnd/Board";
import { Icon } from "../../ui/Icon";
import { MenuAt } from "../../ui/Menu";
import { Note } from "../../ui/Note";
import { Page } from "../../ui/Page";
import { say } from "../../ui/say";
import { type CardAction, deckActions, freePlaces, playedTo, targets } from "./actions";
import { BACK } from "./CardFace";
import { CardPanel } from "./CardPanel";
import { Controls, LifePoints, VIEWS } from "./Controls";
import { type Action, bottomOf, type Card, type Duel, findCard, nameOf, otherOf, PHASES, type PileZone, type Side } from "./duel";
import { areaName, type Choosing, Hand, Mat, readArea } from "./Mat";
import { type OpenPile, PileWindow } from "./PileWindow";
import { useDuel } from "./useDuel";

function useMedia(query: string): boolean {
  return useSyncExternalStore(
    (listener) => {
      const media = window.matchMedia(query);
      media.addEventListener("change", listener);
      return () => media.removeEventListener("change", listener);
    },
    () => window.matchMedia(query).matches,
  );
}

const DONE_WITH_MORE = new Set<Action["action"]>(["set_phase", "next_phase", "next_turn", "draw", "shuffle", "new_hand", "spawn_token", "set_view"]);
const SHORTCUT_VERBS = { g: "to_gy", b: "banish", h: "to_hand", p: "change_position" } as const;

/** A running game. */
export function Table({ duel: loaded, library, onSetup }: { duel: Duel; library: Library | undefined; onSetup: () => void }) {
  const { duel, act, problem } = useDuel(loaded);
  const wide = useMedia("(min-width: 1100px)");
  const phone = useMedia("(max-width: 699px)");
  const [picked, setPicked] = useState<string>();
  const [looked, setLooked] = useState<string>();
  /** An action that still needs a place or another card. `from`: where the card lay then. */
  const [pending, setPending] = useState<{ id: string; action: CardAction; from: string }>();
  const [pile, setPile] = useState<OpenPile>();
  const [deckMenu, setDeckMenu] = useState<{ element: HTMLElement; player: Side }>();
  const [searched, setSearched] = useState<Side>();
  const [more, setMore] = useState(false);
  const [life, setLife] = useState<Side>();
  const [shownHand, setOtherHand] = useState<boolean>();

  const bottom = bottomOf(duel);
  const top = otherOf(bottom);
  /** On a phone the own hand needs the room; in the turn of the other side its hand is there by itself. */
  const otherHand = shownHand ?? (!phone || duel.active === top);
  const alone = duel.p2.deck_name === null;
  const onTable = (id: string | undefined) => {
    const card = id === undefined ? undefined : findCard(duel, id);
    return card && !["MAIN_DECK", "EXTRA_DECK", "GY", "BANISHED"].includes(card.zone) ? card : undefined;
  };
  const selected = onTable(picked);
  const looking = onTable(looked);

  const cancel = () => setPending(undefined);
  const doIt = (action: Action) => {
    act(action);
    keepFocus();
  };
  const chosen = (next: Action) => {
    cancel();
    doIt(next);
  };
  const choosing = ((): Choosing | undefined => {
    const card = pending && findCard(duel, pending.id);
    if (!card || lies(card) !== pending.from) return undefined;
    const { action } = pending;
    if (action.choose) {
      const attack = action.choose === "attack";
      return {
        card,
        text: attack ? `${nameOf(card)} attacks. Tap the monster.` : `Tap the monster ${nameOf(card)} is attached to.`,
        cards: targets(duel, card, action.choose).map(({ id }) => id),
        onCard: (id) => chosen(attack ? { action: "attack", card: card.id, target: id } : { action: "attach_material", card: card.id, to: id }),
        ...(attack && { direct: () => chosen({ action: "attack", card: card.id }) }),
      };
    }
    return {
      card,
      text: `${nameOf(card)}, ${action.how ?? action.label.toLowerCase()}. Tap a free place.`,
      places: freePlaces(duel, card, action),
      onPlace: (place) => chosen(playedTo(card, action.verb!, place)),
    };
  })();
  useClosesOnBack(choosing !== undefined, cancel);

  /** The card goes to the board; a deck that was looked through is shuffled afterwards. */
  const goOn = () => {
    setPicked(undefined);
    setPile(undefined);
    if (pile?.zone === "MAIN_DECK") setSearched(pile.player);
  };
  const run = (action: CardAction, card: Card) => {
    if (action.do) return doIt(action.do);
    if (action.choose) {
      if (targets(duel, card, action.choose).length === 0) {
        if (action.choose === "attack") return doIt({ action: "attack", card: card.id });
        return void say("There is no monster it could be attached to");
      }
    } else {
      const [place, another] = freePlaces(duel, card, action);
      if (!place) return void say("There is no free place for it");
      if (!another) {
        goOn();
        return doIt(playedTo(card, action.verb!, place));
      }
    }
    goOn();
    setPending({ id: card.id, action, from: lies(card) });
  };
  const pick = (card: Card) => {
    cancel();
    setPicked((before) => (before === card.id && wide ? undefined : card.id));
  };
  const openPile = (player: Side, zone: PileZone, element: HTMLElement) => {
    cancel();
    if (zone === "MAIN_DECK") setDeckMenu({ element, player });
    else setPile({ player, zone });
  };
  const lookThrough = (player: Side) => {
    setPile({ player, zone: "MAIN_DECK" });
    act({ action: "mark_searched", player });
  };
  const closePile = () => {
    if (pile?.zone === "MAIN_DECK" && !pile.top) setSearched(pile.player);
    setPile(undefined);
  };
  const onDrop = (id: string, to: Drop | undefined) => {
    if (!to) return;
    const { zone, slot, player } = readArea(to.area);
    cancel();
    act({ action: "move", card: id, zone, slot, player, bottom: false });
  };
  const startOver = () => act({ action: "reset_duel" }, () => say("Started over", { undo: () => act({ action: "undo" }) }));

  /** How the focus came to where it is. `:focus-visible` does not tell: it is also true once a key is pressed. */
  const byKeys = useRef(false);
  const onKey = useEffectEvent((event: KeyboardEvent) => {
    if (event.ctrlKey || event.metaKey || event.altKey || event.defaultPrevented) return;
    if (event.key === "Escape" && choosing) {
      event.preventDefault();
      return cancel();
    }
    const focus = document.activeElement;
    if (focus?.matches("input:not([type=radio]):not([type=checkbox]), textarea, select, [contenteditable]") || document.querySelector("[role=dialog] :focus, [role=menu]")) return;
    const key = event.key.toLowerCase();
    if (key === " ") {
      // Whoever goes from button to button with the keyboard presses them with Space.
      if (byKeys.current && focus?.matches("button, a, summary, input")) return;
      act({ action: "next_phase" });
    } else if (key === "d") act({ action: "draw", player: bottom, count: 1 });
    else if (key === "z" && duel.can_undo) act({ action: "undo" });
    else if (key === "y" && duel.can_redo) act({ action: "redo" });
    else if (key === "f" && selected) act({ action: "toggle_face_down", card: selected.id });
    else if (key in SHORTCUT_VERBS && selected) doIt({ action: "play", card: selected.id, verb: SHORTCUT_VERBS[key as keyof typeof SHORTCUT_VERBS] });
    else return;
    event.preventDefault();
  });
  useEffect(() => {
    const listener = (event: KeyboardEvent) => {
      if (event.key === "Tab" || event.key.startsWith("Arrow")) byKeys.current = true;
      onKey(event);
    };
    const pointer = () => {
      byKeys.current = false;
    };
    window.addEventListener("keydown", listener);
    window.addEventListener("pointerdown", pointer, true);
    return () => {
      window.removeEventListener("keydown", listener);
      window.removeEventListener("pointerdown", pointer, true);
    };
  }, []);

  const phase = PHASES.find(({ value }) => value === duel.phase)!.name;
  const hands = VIEWS.find(({ value }) => value === duel.view)!.label.toLowerCase();
  const first = (duel.setup.first ?? "p1") === bottom;
  const mat = { duel, selected: picked, choosing, onCard: pick, onLook: (card: Card | undefined) => setLooked(card?.id) };
  const player = (side: Side) => (
    <div className="play-player">
      <div>
        <h2>{duel[side].deck_name ?? "Empty side"}{duel.active === side && <span>, {side === bottom ? "your" : "their"} turn {duel.turn}</span>}</h2>
        {side === top && phone && duel[side].hand.length > 0
          ? <button type="button" className="play-show" aria-expanded={otherHand} onClick={() => setOtherHand(!otherHand)}>{cardsInHand(duel[side].hand.length)}<Icon name={otherHand ? "up" : "down"} /></button>
          : <p className="small">{duel.active === side ? phase : cardsInHand(duel[side].hand.length)}</p>}
      </div>
      <button type="button" className="play-points" aria-label={`Life points ${duel[side].lp}, change`} onClick={() => setLife(side)}>{duel[side].lp}</button>
    </div>
  );
  const shuffleFor = searched && !pile && !choosing && duel[searched].searched ? searched : undefined;
  const panelCard = looking ?? selected;

  return (
    <Page
      title="Playtest"
      intro={!phone && `${duel.p1.deck_name}${alone ? " alone" : ` against ${duel.p2.deck_name}`}, ${first ? "you go" : "the other side goes"} first, ${hands}`}
      actions={!phone && <><Button onClick={onSetup}>Change</Button><Button look="danger" onClick={startOver}>Start over</Button></>}
    >
      {problem && <Note kind="bad" action={<><Button small onClick={problem.again}>Try again</Button><Button small look="quiet" onClick={problem.leave}>Leave it out</Button></>}>{problem.text} The last action may not have arrived. Trying again is safe.</Note>}
      <p className="sr" role="status">{duel.log[0]?.text}</p>
      <div className="play" style={BACK}>
        <div className="play-board" tabIndex={-1}>
          <Board keyboard={false} onDrop={onDrop} areaName={(area) => areaName(area, bottom)}>
            {player(top)}
            {otherHand && duel[top].hand.length > 0 && <Hand {...mat} player={top} small label="Hand of the other side" />}
            <Mat {...mat} onPile={openPile} />
            {player(bottom)}
            <Hand {...mat} player={bottom} label="Your hand" />
          </Board>
          {choosing && (
            <div className="play-choosing" role="status">
              <span>{choosing.text}</span>
              {"direct" in choosing && choosing.direct && <Button small onClick={choosing.direct}>Attack directly</Button>}
              <Button small look="quiet" onClick={cancel}>Cancel</Button>
            </div>
          )}
          {phone && (
            <div className="play-bar">
              <Button look="main" onClick={() => act({ action: "next_phase" })}>Next phase</Button>
              <Button onClick={() => act({ action: "draw", player: bottom, count: 1 })}>Draw</Button>
              <IconButton icon="undo" label="Undo" disabled={!duel.can_undo} onClick={() => act({ action: "undo" })} />
              <IconButton icon="more" label="More actions" aria-haspopup="dialog" onClick={() => setMore(true)} />
            </div>
          )}
        </div>
        {!phone && (
          <aside className="play-aside" aria-label="Card and game">
            {wide && (panelCard
              ? <CardPanel card={panelCard} library={library} looking={panelCard.id !== selected?.id} onAction={run} onCard={pick} />
              : <p className="play-panel play-panel--none small"><Icon name="info" />Click a card for its actions, or drag it to its place.</p>)}
            <Controls duel={duel} act={act} onSetup={onSetup} onStartOver={startOver} />
          </aside>
        )}
      </div>

      {!wide && (
        <Dialog open={selected !== undefined && !choosing} onClose={() => setPicked(undefined)} title={selected ? nameOf(selected) : ""}>
          {selected && (
            <CardPanel
              all
              card={selected}
              library={library}
              onCard={pick}
              onAction={(action, card) => {
                setPicked(undefined);
                run(action, card);
              }}
            />
          )}
        </Dialog>
      )}
      <MenuAt
        anchor={deckMenu?.element ?? null}
        label="Deck"
        entries={deckMenu ? deckEntries(duel, deckMenu.player, act, lookThrough, (side) => {
          act({ action: "excavate", player: side, count: 3 });
          setPile({ player: side, zone: "MAIN_DECK", top: true });
        }) : []}
        onClose={() => setDeckMenu(undefined)}
      />
      {pile && <PileWindow duel={duel} open={pile} act={act} onAction={run} onClose={closePile} onZone={(zone) => (zone === "MAIN_DECK" ? lookThrough(pile.player) : setPile({ player: pile.player, zone }))} />}
      <Dialog
        open={shuffleFor !== undefined}
        onClose={() => setSearched(undefined)}
        title="You looked through the deck"
        actions={
          <>
            <Button look="quiet" onClick={() => setSearched(undefined)}>Later</Button>
            <Button look="main" onClick={() => {
              setSearched(undefined);
              if (shuffleFor) act({ action: "shuffle", player: shuffleFor });
            }}>Shuffle</Button>
          </>
        }
      >
        <p>Shuffle it before you go on.</p>
      </Dialog>
      <Dialog open={life !== undefined} onClose={() => setLife(undefined)} title={life === top ? "Life points of the other side" : "Your life points"}>
        {life && <LifePoints duel={duel} player={life} act={(action) => {
          act(action);
          setLife(undefined);
        }} />}
      </Dialog>
      <Dialog open={more && phone} onClose={() => setMore(false)} title="More">
        <Controls
          duel={duel}
          act={(action) => {
            act(action);
            if (DONE_WITH_MORE.has(action.action)) setMore(false);
          }}
          onSetup={() => {
            setMore(false);
            onSetup();
          }}
          onStartOver={() => {
            setMore(false);
            startOver();
          }}
        />
      </Dialog>
    </Page>
  );
}

/** The button that was pressed may be gone with its card; the keyboard goes on from the board. */
function keepFocus() {
  setTimeout(() => {
    if (document.activeElement === document.body) document.querySelector<HTMLElement>(".play-board")?.focus({ preventScroll: true });
  });
}
const lies = ({ zone, slot, controller }: Card): string => `${zone} ${slot} ${controller}`;
const cardsInHand = (count: number): string => `${count} ${count === 1 ? "card" : "cards"} in hand`;

function deckEntries(duel: Duel, player: Side, act: (action: Action) => void, onLook: (player: Side) => void, onReveal: (player: Side) => void) {
  const { deck, hand } = duel[player];
  const [draw, ...others] = deckActions(player, deck[0]).map((entry) => ({ label: entry.label, disabled: deck.length === 0, onSelect: () => act(entry.do) }));
  return [
    draw!,
    { label: "Look through it", disabled: deck.length === 0, onSelect: () => onLook(player) },
    ...others,
    { label: "Reveal top 3", disabled: deck.length === 0, onSelect: () => onReveal(player) },
    { label: "New hand of 5", disabled: deck.length + hand.length === 0, onSelect: () => act({ action: "new_hand", player, size: 5 }) },
  ];
}
