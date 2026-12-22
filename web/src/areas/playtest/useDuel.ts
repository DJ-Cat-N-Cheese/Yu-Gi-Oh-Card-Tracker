import { useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";

import { api, take } from "../../api/client";
import { ApiError, messageOf } from "../../api/errors";
import { setLastUndo } from "../../data/lastUndo";
import { newKey } from "../../data/tries";
import { say } from "../../ui/say";
import { duelQuery, newer } from "./data";
import type { Action, Duel } from "./duel";
import { expected, fell } from "./expect";

interface Step {
  key: string;
  do: Action;
  after: ((duel: Duel) => void) | undefined;
}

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

  const pump = useCallback(async () => {
    if (running.current) return;
    running.current = true;
    const { queryKey } = duelQuery(id);
    while (queue.current.length > 0) {
      const step = queue.current[0]!;
      try {
        // The key makes a repeated request safe: the card is not drawn twice.
        const answer = await take(api.POST("/api/v1/playtest/duels/{duel_id}/actions", { params: { path: { duel_id: id } }, body: { key: step.key, do: step.do } }));
        client.setQueryData<Duel>(queryKey, (old) => newer(old, answer));
        queue.current = queue.current.slice(1);
        setSteps(queue.current);
        const shown = fell(answer, step.do);
        if (shown) say(shown, { brief: true });
        step.after?.(answer);
      } catch (error) {
        if (error instanceof ApiError && (error.code === "not_possible" || error.status === 404)) {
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
    if (duel.can_undo) setLastUndo(() => act({ action: "undo" })); // again after each step, as Ctrl+Z uses it up
  }, [duel, act]);
  useEffect(() => () => setLastUndo(() => undefined), []);

  let shown = duel;
  for (const step of steps) {
    const next = expected(shown, step.do);
    if (!next) break; // from here on only the server knows
    shown = next;
  }
  return {
    duel: shown,
    act,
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
