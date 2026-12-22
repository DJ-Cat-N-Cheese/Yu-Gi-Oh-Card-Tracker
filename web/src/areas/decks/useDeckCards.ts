import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useEffectEvent, useRef, useState } from "react";

import { api, take } from "../../api/client";
import { useChange } from "../../data/change";
import { setLastUndo } from "../../data/lastUndo";
import { say } from "../../ui/say";
import { type Deck, deckKey, type Place } from "./data";
import { backTo, begin, type Cards, redo, sameCards, type Steps, step, undo } from "./deck";

const WAIT_MS = 350;
const cardsOf = ({ main = [], extra = [], side = [] }: { [section in keyof Cards]?: Cards[section] | undefined }): Cards => ({ main, extra, side });

/**
 * The cards of a deck while it is edited. Every change shows at once and is saved a moment later, the last state in
 * one request. If somebody else saved the deck meanwhile, nothing is sent until it is decided which one stays.
 */
export function useDeckCards(place: Place, deck: Deck) {
  const client = useQueryClient();
  const [steps, setSteps] = useState<Steps>(() => begin(cardsOf(deck)));
  /** What the server has, as far as this page knows. */
  const [saved, setSaved] = useState<Cards>(() => cardsOf(deck));
  const [seen, setSeen] = useState<Deck>(deck);
  const [theirs, setTheirs] = useState<Cards>();
  const latest = useRef({ now: steps.now, saved, held: false });
  const left = useRef(false);

  const change = useChange<Cards, Deck>({
    send: (cards, once) =>
      take(api.PUT("/api/v1/decks/{filename}", {
        params: { path: { filename: place.filename }, query: { folder: place.folder } },
        body: { main: [...cards.main], extra: [...cards.extra], side: [...cards.side] },
        headers: once,
      })),
    refreshes: ["decks"],
    onSaved: (output, cards) => {
      // At once, so that an older answer cannot look like a change of somebody else.
      client.setQueryData<Deck>(deckKey(place), (old) => output ?? (old && { ...old, ...cardsOf(cards) as Pick<Deck, "main" | "extra" | "side"> }));
      setSaved(cards);
      latest.current.saved = cards;
      if (left.current && !sameCards(latest.current.now, cards)) setTimeout(() => change.run(latest.current.now));
    },
    onNotSaved: (problem) => {
      if (problem.saved === "no") setSteps((before) => backTo(before, latest.current.saved));
    },
  });

  const { busy, settle } = change;
  const unknown = change.problem?.saved === "unknown";
  const unsaved = !sameCards(steps.now, saved);

  // The deck came from the server again.
  if (deck !== seen && !busy) {
    setSeen(deck);
    const incoming = cardsOf(deck);
    if (!sameCards(incoming, saved)) {
      if (sameCards(incoming, steps.now)) setSaved(incoming);
      else if (unsaved) setTheirs(incoming);
      else {
        setSaved(incoming);
        setSteps(begin(incoming));
      }
    }
  }
  const news = useRef(saved);
  useEffect(() => {
    latest.current = { now: steps.now, saved, held: unknown || theirs !== undefined };
    // Not by a change of this page: its steps would have an earlier state.
    if (saved !== news.current && steps.past.length === 0 && steps.now === saved && !busy) say("This deck was changed on another device");
    news.current = saved;
  }, [steps, saved, unknown, theirs, busy]);
  // An answer was lost, but the deck is as it was meant to be: it was saved.
  useEffect(() => {
    if (unknown && !busy && !unsaved) settle();
  }, [unknown, busy, unsaved, settle]);

  const save = useEffectEvent((cards: Cards) => change.run(cards));
  useEffect(() => {
    if (!unsaved || busy || unknown || theirs) return;
    const timer = setTimeout(() => save(steps.now), WAIT_MS);
    return () => clearTimeout(timer);
  }, [steps.now, unsaved, busy, unknown, theirs]);
  useEffect(() => {
    left.current = false;
    return () => {
      left.current = true;
      const { now, saved: there, held } = latest.current;
      if (!held && !sameCards(now, there)) save(now);
    };
  }, []);
  useEffect(() => {
    if (!unsaved) return;
    const ask = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", ask);
    return () => window.removeEventListener("beforeunload", ask);
  }, [unsaved]);

  const back = useCallback(() => setSteps(undo), []);
  const canUndo = steps.past.length > 0;
  useEffect(() => {
    if (steps.past.length > 0) setLastUndo(back); // again after each step, as Ctrl+Z uses it up
  }, [steps, back]);
  useEffect(() => () => setLastUndo(() => undefined), []);

  return {
    cards: steps.now,
    /** Nothing can be changed until it is known what the server has. */
    locked: unknown || theirs !== undefined,
    unsaved,
    change,
    set: (next: Cards) => setSteps((before) => step(before, next)),
    undo: canUndo ? back : undefined,
    /** For a message: takes the newest step back, whenever it is pressed. */
    back,
    redo: steps.future.length > 0 ? () => setSteps(redo) : undefined,
    /** Somebody else saved the deck while this page had changes of its own. */
    conflict: theirs && {
      theirs,
      take: () => {
        setSaved(theirs);
        setSteps(begin(theirs));
        setTheirs(undefined);
      },
      keep: () => {
        setSaved(theirs); // so the own cards count as unsaved and are sent
        setTheirs(undefined);
      },
    },
  };
}
