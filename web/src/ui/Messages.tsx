import { useSyncExternalStore } from "react";

import { messageStore } from "./say";
import { useOverlays } from "./overlays/load";

/**
 * Once in the app. Two areas for screen readers are always in the page and only their text changes, because an
 * area that appears together with its text is often not read out. The visible messages come from the library.
 */
export function Messages() {
  const messages = useSyncExternalStore(messageStore.subscribe, messageStore.get);
  const { module: parts } = useOverlays(messages.length > 0);
  const last = (bad: boolean) => messages.findLast((message) => message.bad === bad);
  return (
    <>
      <Spoken role="status" message={last(false)} />
      <Spoken role="alert" message={last(true)} />
      {parts && <parts.Toasts messages={messages} />}
    </>
  );
}

function Spoken({ role, message }: { role: "status" | "alert"; message: ReturnType<typeof messageStore.get>[number] | undefined }) {
  // The same text twice in a row would be no change; the invisible sign at the end makes it one.
  const again = message && message.id % 2 === 0 ? "\u00a0" : "";
  return (
    <div className="sr" role={role} aria-live={role === "alert" ? "assertive" : "polite"} aria-atomic="true" data-messages={role}>
      {message && message.text.replace(/\.$/, "") + (message.also ? `. ${message.action?.label} and ${message.also.label} are possible.` : message.undo ? ". Undo is under More." : message.action ? `. ${message.action.label} is possible.` : ".") + again}
    </div>
  );
}
