import "./playtest.css";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useEffectEvent, useRef, useState } from "react";
import { useNavigate } from "react-router";

import { api, take } from "../../api/client";
import { ApiError, messageOf } from "../../api/errors";
import { useChange } from "../../data/change";
import { useOpenLibrary } from "../../data/openLibrary";
import { Button, ButtonLink } from "../../ui/Button";
import { Loading } from "../../ui/Loading";
import { NotSavedNote } from "../../ui/NotSavedNote";
import { Empty, Page } from "../../ui/Page";
import { say } from "../../ui/say";
import { useAddress } from "../../ui/useAddress";
import { deckNamesQuery, deckRef, decksAsked, deckTitle, duelAddress, duelQuery, duelsQuery, setupFor } from "./data";
import type { Setup } from "./duel";
import { SetupDialog } from "./SetupDialog";
import { Table } from "./Table";

/** `?duel=`: a running game. `?deck=&against=`: starts one with these decks, or asks if none of them is there. None: the last one goes on. */
export function Component() {
  const client = useQueryClient();
  const go = useNavigate();
  const [params] = useAddress();
  const id = params.get("duel");
  const { deck, against } = decksAsked(params);
  const asks = deck !== undefined || against !== undefined;
  const wanted = JSON.stringify([deck, against]);
  const { library } = useOpenLibrary();
  const decks = useQuery(deckNamesQuery);
  const running = useQuery(duelsQuery);
  // A game that has ended is not asked for again: "Loading" would take away "New game" for a moment.
  const [over, setOver] = useState<string>();
  const duel = useQuery({ ...duelQuery(id ?? ""), enabled: id !== null && id !== over });
  const [setup, setSetup] = useState<boolean>(); // undefined: nobody opened or closed it

  const start = useChange({
    send: (body: Setup, once) => take(api.POST("/api/v1/playtest/duels", { body, headers: once })),
    refreshes: [],
    onSaved: (made) => {
      setSetup(false);
      void client.invalidateQueries({ queryKey: duelsQuery.queryKey });
      if (!made) return;
      client.setQueryData(duelQuery(made.id).queryKey, made);
      void go(duelAddress(made.id), { replace: id === null });
    },
  });
  const suggested = decks.data && running.data && setupFor(deck, decks.data, duel.data?.setup ?? running.data[0]?.setup, against);
  const ready = suggested !== undefined;
  const isThere = (deckId: string | undefined) => decks.data?.some((one) => one.id === deckId) ?? false;
  const nobody = asks && ready && !isThere(deck) && !isThere(against);

  const asked = useRef<string>(undefined);
  const begin = useEffectEvent((decksWanted: string) => {
    if (asked.current === decksWanted) return;
    asked.current = decksWanted;
    const gone = [deck, against].filter((one) => one !== undefined && !isThere(one));
    const { you, other } = suggested!;
    const instead = nobody ? "" : isThere(deck) ? (other ? ` The game is against ${deckTitle(other)}.` : " The game is without an opponent.") : ` The game is with ${deckTitle(you)}.`;
    if (gone.length > 0) say(`Not found: ${gone.map((one) => deckTitle(deckRef(one!))).join(", ")}.${instead}`, { bad: true });
    if (!nobody) start.run(suggested!);
  });
  useEffect(() => {
    if (id === null && asks && ready) begin(wanted);
  }, [id, wanted, asks, ready]);
  const latest = running.data?.[0]?.id;
  useEffect(() => {
    if (id === null && !asks && latest) void go(duelAddress(latest), { replace: true });
  }, [id, asks, latest, go]);

  const failed = duel.error ?? (id === null ? (decks.error ?? running.error) : null);
  const ended = failed instanceof ApiError && failed.status === 404;
  if (ended && id !== null && over !== id) setOver(id);
  const isOpen = setup ?? (nobody && id === null);
  const dialog = isOpen && suggested && decks.data && <SetupDialog decks={decks.data} first={suggested} start={start} onClose={() => setSetup(false)} />;
  if (id !== null && duel.data && !ended) return <><Table key={id} duel={duel.data} library={library} onSetup={() => setSetup(true)} />{dialog}</>;

  const newGame = <Button look="main" disabled={!ready} onClick={() => setSetup(true)}>New game</Button>;
  const content = () => {
    if (ended) return <Empty icon="play" title="This game has ended" action={newGame}>A game ends after a day without a move, and when OpenYuGi starts again.</Empty>;
    if (failed) {
      const again = () => void Promise.all([decks.refetch(), running.refetch(), id !== null && duel.refetch()]);
      return <Empty icon="warning" title="The game could not be loaded" action={<Button onClick={again}>Try again</Button>}>{messageOf(failed)}</Empty>;
    }
    if (start.problem && !isOpen) return <NotSavedNote change={start} />;
    if (nobody && id === null) return <Empty icon="play" title="Choose the decks" action={newGame} />;
    if (id !== null || !decks.data || !running.data || running.data.length > 0 || (asks && ready)) return <Loading label="Loading the game" lines={6} />;
    if (!ready) return <Empty icon="decks" title="There is no deck yet" action={<ButtonLink look="main" to="/decks">Go to the decks</ButtonLink>}>Make or import a deck to try it here.</Empty>;
    return <Empty icon="play" title="Try a deck" action={newGame}>Alone, or against another of your decks. The decks themselves are never changed.</Empty>;
  };
  return <Page title="Playtest">{content()}{dialog}</Page>;
}
