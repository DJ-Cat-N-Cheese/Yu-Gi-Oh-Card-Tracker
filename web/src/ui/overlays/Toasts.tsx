import { Toast } from "@base-ui/react/toast";
import { type RefObject, useEffect, useRef } from "react";

import { Icon } from "../Icon";
import { closeMessage, type Message } from "../say";

const SHOWN_MS = 5000;
const BRIEF_MS = 3000;
const WITH_UNDO_MS = 8000; // time to read, decide and get there. The library waits while the pointer or the focus is on a message

export function Toasts({ messages }: { messages: readonly Message[] }) {
  return (
    <Toast.Provider timeout={SHOWN_MS} limit={3}>
      <List messages={messages} />
    </Toast.Provider>
  );
}

const timeOf = ({ bad, brief, action }: Message): number => (bad ? 0 : action ? WITH_UNDO_MS : brief ? BRIEF_MS : SHOWN_MS);

function List({ messages }: { messages: readonly Message[] }) {
  const { toasts, add, update, close } = Toast.useToastManager<Message>();
  const viewport = useRef<HTMLDivElement>(null);
  const shown = useRef(new Map<number, Message>());
  const endedAt = useRef(-Infinity);
  useFocusByKey(viewport, endedAt);
  useEffect(() => {
    const now = new Map(messages.map((message) => [message.id, message]));
    for (const id of shown.current.keys()) {
      if (now.has(id)) continue;
      endedAt.current = performance.now();
      close(String(id));
    }
    for (const message of messages) {
      const before = shown.current.get(message.id);
      if (before === message) continue;
      if (before) {
        update(String(message.id), { title: message.text, data: message, timeout: timeOf(message) });
        continue;
      }
      add({
        id: String(message.id),
        title: message.text,
        data: message,
        timeout: timeOf(message),
        onClose: () => closeMessage(message.id),
      });
    }
    shown.current = now;
  }, [messages, add, update, close]);

  return (
    <Toast.Portal>
      {/* Read out by the areas in Messages.tsx, so not a second time here. The library hides the close button of a
          stack until it is opened; here all messages are always open. */}
      <Toast.Viewport ref={viewport} className="msgs" aria-live="off" aria-label="Messages">
        {toasts.map((toast) => (
          <Toast.Root key={toast.id} toast={toast} className={toast.data?.bad ? "toast toast--bad" : "toast"} swipeDirection={["down", "right"]}>
            {toast.data?.bad && <Icon name="warning" />}
            <Toast.Title className="toast-text" render={<span />} />
            {toast.data?.action && (
              <Toast.Action
                className="toast-action"
                onClick={() => {
                  toast.data?.action?.run();
                  close(toast.id);
                }}
              >
                {toast.data.action.label}
              </Toast.Action>
            )}
            <Toast.Close className="toast-action toast-close" aria-label="Close message" aria-hidden={false}>
              <Icon name="close" />
            </Toast.Close>
          </Toast.Root>
        ))}
      </Toast.Viewport>
    </Toast.Portal>
  );
}

const JUST_ENDED_MS = 2000;

/**
 * F6 goes to the button of the newest message, and back to where the focus was. The library only knows the way there.
 * If the message has just ended, the focus goes to the page: the Enter that was meant for Undo must not press
 * the button that had the focus before.
 */
function useFocusByKey(viewport: RefObject<HTMLDivElement | null>, endedAt: RefObject<number>): void {
  useEffect(() => {
    let before: Element | null = null;
    const onKey = (event: KeyboardEvent) => {
      const list = viewport.current;
      const newest = list?.querySelector<HTMLElement>(".toast:not([data-ending-style]) .toast-action");
      if (event.key !== "F6" || !list) return;
      if (!newest) {
        if (performance.now() - endedAt.current > JUST_ENDED_MS) return; // F6 belongs to the browser again
        event.preventDefault();
        document.querySelector<HTMLElement>("#content")?.focus({ preventScroll: true });
        return;
      }
      event.preventDefault();
      event.stopImmediatePropagation();
      if (list.contains(document.activeElement)) {
        if (before instanceof HTMLElement) before.focus({ preventScroll: true });
      } else {
        before = document.activeElement;
        newest.focus({ preventScroll: true });
      }
    };
    window.addEventListener("keydown", onKey, { capture: true });
    return () => window.removeEventListener("keydown", onKey, { capture: true });
  }, [viewport, endedAt]);
}
