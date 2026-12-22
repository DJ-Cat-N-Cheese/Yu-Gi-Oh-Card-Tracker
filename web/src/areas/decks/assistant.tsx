import type { QueryClient } from "@tanstack/react-query";

import { ApiError } from "../../api/errors";
import { type Once, sendAttempt } from "../../data/change";
import { forgetUndo, setLastUndo } from "../../data/lastUndo";
import { refresh } from "../../data/refresh";
import { failedText, newKey } from "../../data/tries";
import { ButtonLink } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { say } from "../../ui/say";

const GUIDE = "https://github.com/DJ-Cat-N-Cheese/Yu-Gi-Oh-Card-Tracker/blob/main/docs/MCP.md";

export function ConnectDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  return (
    <Dialog open={open} onClose={onClose} title="Connect your assistant" actions={<ButtonLink look="main" to="/settings">Open the settings</ButtonLink>}>
      <ol className="decks-steps">
        <li>Create an API key in the settings. Choose “Read and suggest only”.</li>
        <li>Add OpenYuGi to Claude, or another assistant that speaks MCP, with this key. The <a href={GUIDE} target="_blank" rel="noreferrer">guide</a> has the lines to copy.</li>
        <li>Ask it for a deck, or open a deck and ask about it.</li>
      </ol>
      <p className="small">With this key it reads decks and cards and suggests; a deck changes when you press Apply. With a “write” key it can change your decks itself.</p>
    </Dialog>
  );
}

/** Somebody was faster on another device: `null`, and it is said. Trying again cannot help, the page shows what is there now. */
export const unlessDecided = <Output,>(answer: Promise<Output>): Promise<Output | null> =>
  answer.catch((error: unknown) => {
    if (!(error instanceof ApiError && error.code === "already_decided")) throw error;
    say(error.message);
    return null;
  });

type Send = (once: Once) => Promise<unknown>;

/** Says what was decided about something of an assistant; Undo opens it again, Redo decides the same again, also after the page was left. */
export function sayDecided(client: QueryClient, text: string, bringBack: Send, decide: Send): void {
  const attempt = (send: Send, done: () => void, not: string) => {
    const first = { key: newKey(), input: undefined, send: (_: undefined, once: Once) => send(once) }; // the same for every try
    const run = () => {
      sendAttempt(first)
        .then(done, (error: unknown) => say(failedText(error, not), { bad: true, action: { label: "Try again", run } }))
        .finally(() => void refresh(client, ["decks"]));
    };
    return run;
  };
  const redo = attempt(decide, () => sayDecided(client, text, bringBack, decide), "Not done again");
  const takeBack = attempt(bringBack, () => say(`Undone: ${text}`, { action: { label: "Redo", run: redo } }), "Not undone");
  const undo = () => {
    forgetUndo(undo);
    takeBack();
  };
  setLastUndo(undo);
  say(text, { undo });
}
