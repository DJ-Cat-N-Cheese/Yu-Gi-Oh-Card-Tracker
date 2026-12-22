import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";

import { api, take } from "../../api/client";
import type { components } from "../../api/schema";
import { useChange } from "../../data/change";
import { sayDone } from "../../data/undo";
import { counted } from "../../ui/Figures";
import { say } from "../../ui/say";
import { questionsQuery, repairQuery } from "./data";
import { type Answers, doneText, idsOf } from "./questions";

type Answered = Pick<components["schemas"]["RepairAnswered"], "answered" | "skipped" | "undo_id"> & { waiting?: boolean; soon?: boolean };
interface Sent {
  answers: Answers;
  /** Of the button. */
  label: string;
  /** Of the card, unless it was a whole group. */
  name?: string | undefined;
}

/**
 * Answers one after the other, in the order in which they were given. A question is gone from the page at once, and
 * comes back if its answer could not be saved.
 */
export function useAnswers() {
  const client = useQueryClient();
  const [waiting, setWaiting] = useState<readonly Sent[]>([]);
  const change = useChange({
    send: ({ answers }: Sent, once): Promise<Answered> =>
      answers.about === "updates"
        ? take(api.POST("/api/v1/updates/catalog/questions", { body: { answers: answers.answers }, headers: once }))
        : take(api.POST("/api/v1/updates/catalog/repair/answers", { body: { answers: answers.answers }, headers: once })),
    refreshes: ["updates", "app", "collections"],
    onSaved: (output, sent) => {
      const ids = new Set(idsOf(sent.answers));
      const skipped = output?.skipped ?? [];
      if (skipped.length === 0) {
        // Until the new list is here.
        client.setQueryData(questionsQuery.queryKey, (old) => old?.filter(({ id }) => !ids.has(id)));
        client.setQueryData(repairQuery.queryKey, (old) => old && { ...old, groups: old.groups.map((group) => ({ ...group, entries: group.entries.filter(({ id }) => !ids.has(id)) })).filter(({ entries }) => entries.length > 0) });
      }
      setWaiting((old) => old.filter((one) => one !== sent));
      if (output?.answered) sayDone(client, output.waiting ? (output.soon ? "Saved. Corrected right after this check" : "Saved. Corrected once updates are on again") : doneText(sent.label, output.answered, sent.name), output);
      else if (output && skipped.length === 0) say("Already answered on another device");
      if (skipped.length > 0) say(`${counted(skipped.length, "question")} still open: ${skipped[0]!.reason}`, { bad: true });
    },
    onNotSaved: () => setWaiting([]), // all of them are questions again
  });
  const { run, busy } = change;
  const next = waiting[0];
  useEffect(() => {
    if (next && !busy) run(next);
  }, [next, busy, run]);

  const unsent = useRef(0);
  useEffect(() => {
    unsent.current = waiting.length - (busy ? 1 : 0);
    if (waiting.length === 0) return;
    const ask = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", ask);
    return () => window.removeEventListener("beforeunload", ask);
  }, [waiting, busy]);
  useEffect(() => () => void (unsent.current > 0 && say(`Answers to ${counted(unsent.current, "question")} were not sent`, { bad: true })), []);

  return {
    change,
    answer: (answers: Answers, label: string, name?: string) => setWaiting((old) => [...old, { answers, label, name }]),
    /** Answered here, but the server does not know it yet. */
    hidden: useMemo(() => new Set(waiting.flatMap(({ answers }) => idsOf(answers))), [waiting]),
  };
}
