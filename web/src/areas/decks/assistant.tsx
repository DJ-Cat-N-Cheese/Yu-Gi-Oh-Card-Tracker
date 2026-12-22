import type { QueryClient } from "@tanstack/react-query";

import { messageOf } from "../../api/errors";
import { forgetUndo, setLastUndo } from "../../data/lastUndo";
import { refresh } from "../../data/refresh";
import { ButtonLink } from "../../ui/Button";
import { Dialog } from "../../ui/Dialog";
import { say } from "../../ui/say";

const GUIDE = "https://github.com/DJ-Cat-N-Cheese/Yu-Gi-Oh-Card-Tracker/blob/main/docs/MCP.md";

export function ConnectDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  return (
    <Dialog open={open} onClose={onClose} title="Connect your assistant" actions={<ButtonLink look="main" to="/settings">Open the settings</ButtonLink>}>
      <ol className="decks-steps">
        <li>Create an API key in the settings. Its scope “write” is enough.</li>
        <li>Add OpenYuGi to Claude, or another assistant that speaks MCP, with this key. The <a href={GUIDE} target="_blank" rel="noreferrer">guide</a> has the lines to copy.</li>
        <li>Ask it for a deck, or open a deck and ask about it.</li>
      </ol>
      <p className="small">It only suggests. A deck changes when you press Apply.</p>
    </Dialog>
  );
}

/** Says what was decided about something of an assistant; Undo opens it again, also after the page was left. */
export function sayDecided(client: QueryClient, text: string, bringBack: () => Promise<unknown>): void {
  const undo = () => {
    forgetUndo(undo);
    bringBack()
      .then(
        () => say("Undone", { brief: true }),
        (error: unknown) => say(`Not undone. ${messageOf(error)}`, { bad: true, action: { label: "Try again", run: undo } }),
      )
      .finally(() => void refresh(client, ["decks"]));
  };
  setLastUndo(undo);
  say(text, { undo });
}
