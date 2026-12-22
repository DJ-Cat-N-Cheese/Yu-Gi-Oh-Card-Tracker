import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";

import { api, take } from "../../api/client";
import { ApiError, messageOf } from "../../api/errors";
import { forgetUndo, setLastUndo } from "../../data/lastUndo";
import { useLive } from "../../data/live";
import { newKey } from "../../data/tries";
import { say } from "../../ui/say";
import { duelQuery, newer } from "./data";
import type { Action, Duel } from "./duel";
import { expected, fell } from "./expect";

interface Step {
  key: string;
  do: Action;
  /** For the undo of a step from elsewhere: the version somebody saw it in. */
  seen?: number | undefined;
  after: ((duel: Duel) => void) | undefined;
}

/** Undo takes back what was done on this page; the server knows it by this, also after the page was loaded again. */
function thisPage(): string {
  const kept = "openyugi-playtest-page";
  try {
    const known = sessionStorage.getItem(kept) ?? newKey();
    sessionStorage.setItem(kept, known);
    return known;
  } catch {
    return newKey(); // the browser keeps nothing
  }
}
const PAGE = thisPage();

/**
 * The board. An action shows at once where its result is certain, and goes to the server in the order it was made.
 * `duel` is what the server has with everything that is still on the way.
 */
export function useDuel(duel: Duel) {
  const client = useQueryClient();
  const [steps, setSteps] = useState<readonly Step[]>([]);
  const [problem, setProblem] = useState<string>();
  const queue = useRef<Step[]>([]);
  const running = useRef(false);
  const { id } = duel;

  const resume = useRef<() => Promise<void>>(async () => undefined);
  const pump = useCallback(async () => {
    if (running.current) return;
    running.current = true;
    const { queryKey } = duelQuery(id);
    while (queue.current.length > 0) {
      const step = queue.current[0]!;
      try {
        // The key makes a repeated request safe: the card is not drawn twice.
        const answer = await take(api.POST("/api/v1/playtest/duels/{duel_id}/actions", { params: { path: { duel_id: id } }, body: { key: step.key, do: step.do, page: PAGE, ...(step.seen !== undefined && { seen: step.seen }) } }));
        client.setQueryData<Duel>(queryKey, (old) => newer(old, answer));
        queue.current = queue.current.slice(1);
        setSteps(queue.current);
        const shown = fell(answer, step.do);
        if (shown) say(shown, { brief: true });
        step.after?.(answer);
      } catch (error) {
        if (error instanceof ApiError && error.code === "not_your_step") {
          const current = error.current as Duel;
          queue.current = [];
          setSteps([]);
          client.setQueryData<Duel>(queryKey, (old) => newer(old, current));
          const anyway = () => {
            queue.current = [...queue.current, { key: newKey(), do: step.do, after: undefined, seen: current.version }];
            setSteps(queue.current);
            void resume.current();
          };
          say(error.message, { action: { label: step.do.action === "redo" ? "Redo it" : "Undo it", run: anyway } });
        } else if (error instanceof ApiError && (error.code === "not_possible" || error.status === 404)) {
          // What came after it was meant for another board.
          queue.current = [];
          setSteps([]);
          if (error.status === 404) void client.invalidateQueries({ queryKey });
          else say(error.message, { bad: true });
        } else setProblem(messageOf(error));
        break;
      }
    }
    running.current = false;
  }, [client, id]);

  const act = useCallback((action: Action, after?: Step["after"]) => {
    queue.current = [...queue.current, { key: newKey(), do: action, after }];
    setSteps(queue.current);
    void pump();
  }, [pump]);
  useEffect(() => {
    resume.current = pump;
  }, [pump]);
  useEffect(() => {
    if (!duel.can_undo) return;
    const undo = () => act({ action: "undo" });
    setLastUndo(undo); // again after each step, as Ctrl+Z uses it up
    return () => forgetUndo(undo);
  }, [duel, act]);
  // Another device plays on the same board.
  useLive("playtest", ({ topic, data }) => {
    const { queryKey } = duelQuery(id);
    if (topic === `playtest:${id}` && queue.current.length === 0 && (data as { version: number }).version > (client.getQueryData<Duel>(queryKey)?.version ?? 0)) void client.invalidateQueries({ queryKey });
  });
  const waits = steps.length > 0;
  useEffect(() => {
    if (!waits) return;
    const ask = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", ask);
    return () => window.removeEventListener("beforeunload", ask);
  }, [waits]);

  /** For a message: takes back the step it is about, or says that others came after it. */
  const undoOf = useCallback((version: number) => () => {
    if (queue.current.length === 0 && client.getQueryData<Duel>(duelQuery(id).queryKey)?.version === version) act({ action: "undo" });
    else say("The game went on since. Undo takes back one step after the other.", { bad: true });
  }, [act, client, id]);

  let shown = duel;
  for (const step of steps) {
    const next = expected(shown, step.do);
    if (!next) break; // from here on only the server knows
    shown = next;
  }
  return {
    duel: shown,
    act,
    undoOf,
    /** The server was not reached. Nothing more is sent until it is tried again or left. */
    problem: problem && {
      text: problem,
      again: () => {
        setProblem(undefined);
        void pump();
      },
      leave: () => {
        queue.current = [];
        setSteps([]);
        setProblem(undefined);
        void client.invalidateQueries({ queryKey: duelQuery(id).queryKey });
      },
    },
  };
}
