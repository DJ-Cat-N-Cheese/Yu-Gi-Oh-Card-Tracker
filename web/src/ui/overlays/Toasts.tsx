import { Toast } from "@base-ui/react/toast";
import { type RefObject, useCallback, useEffect, useRef, useState } from "react";

import { Icon } from "../Icon";
import { closeMessage, type Message } from "../say";

const SHOWN_MS = 5000;
const BRIEF_MS = 3000;
const WITH_UNDO_MS = 8000; // time to read, decide and get there

export function Toasts({ messages }: { messages: readonly Message[] }) {
  return (
    <Toast.Provider timeout={0} limit={3}>
      <List messages={messages} />
    </Toast.Provider>
  );
}

const timeOf = ({ bad, brief, stays, action }: Message): number => (bad || stays ? 0 : action ? WITH_UNDO_MS : brief ? BRIEF_MS : SHOWN_MS);

function List({ messages }: { messages: readonly Message[] }) {
  const { toasts, add, update, close } = Toast.useToastManager<Message>();
  const viewport = useRef<HTMLDivElement>(null);
  const shown = useRef(new Map<number, Message>());
  const endedAt = useRef(-Infinity);
  const some = toasts.length > 0;
  const [list, setList] = useState<HTMLDivElement | null>(null); // the library puts it into the page a moment later
  const place = useCallback((element: HTMLDivElement | null) => {
    viewport.current = element;
    setList(element);
  }, []);
  // On a phone the page leaves as much room at its end as the messages take, however many and long they are: see shell.css.
  useEffect(() => {
    if (!some || !list) return;
    const { style } = document.documentElement;
    const observer = new ResizeObserver(() => style.setProperty("--msgs", `${list.offsetHeight}px`));
    observer.observe(list);
    return () => {
      observer.disconnect();
      style.removeProperty("--msgs");
    };
  }, [some, list]);
  useFocusByKey(viewport, endedAt);
  useClock(messages, viewport);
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
        update(String(message.id), { title: message.text, data: message });
        continue;
      }
      add({
        id: String(message.id),
        title: message.text,
        data: message,
        onClose: () => closeMessage(message.id),
      });
    }
    shown.current = now;
  }, [messages, add, update, close]);

  return (
    <Toast.Portal>
      {/* Read out by the areas in Messages.tsx, so not a second time here. The library hides the close button of a
          stack until it is opened; here all messages are always open. */}
      <Toast.Viewport ref={place} className="msgs" aria-live="off" aria-label="Messages">
        {toasts.map((toast) => (
          <Toast.Root key={toast.id} toast={toast} className={toast.data?.bad ? "toast toast--bad" : toast.data?.also ? "toast toast--two" : "toast"} swipeDirection={["down", "right"]}>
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
            {toast.data?.also && (
              <button
                type="button"
                className="toast-action"
                onClick={() => {
                  toast.data?.also?.run();
                  close(toast.id);
                }}
              >
                {toast.data.also.label}
              </button>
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

const TICK_MS = 250;
const TYPING_MS = 3000;

/**
 * Closes each message after its time. The time stands still while the pointer or the focus is on a message, while
 * somebody types, and while the tab is hidden.
 */
function useClock(messages: readonly Message[], viewport: RefObject<HTMLDivElement | null>): void {
  const left = useRef(new Map<Message, number>());
  const typedAt = useRef(-Infinity);
  useEffect(() => {
    const onInput = () => (typedAt.current = Date.now());
    document.addEventListener("input", onInput, { capture: true });
    return () => document.removeEventListener("input", onInput, { capture: true });
  }, []);
  useEffect(() => {
    left.current = new Map(messages.map((message) => [message, left.current.get(message) ?? timeOf(message)]));
    const ending = messages.filter((message) => timeOf(message) > 0);
    if (ending.length === 0) return;
    let before = Date.now();
    const timer = setInterval(() => {
      const now = Date.now();
      const passed = Math.min(now - before, 2 * TICK_MS); // while the page stood still nobody saw the message
      before = now;
      const list = viewport.current;
      if (document.hidden || now - typedAt.current < TYPING_MS || list?.contains(document.activeElement) || list?.querySelector(".toast:hover")) return;
      for (const message of ending) {
        const time = left.current.get(message)! - passed;
        left.current.set(message, time);
        if (time <= 0) closeMessage(message.id);
      }
    }, TICK_MS);
    return () => clearInterval(timer);
  }, [messages, viewport]);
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
