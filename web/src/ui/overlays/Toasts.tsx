import { Toast } from "@base-ui/react/toast";
import { useEffect, useRef } from "react";

import { Icon } from "../Icon";
import { closeMessage, type Message } from "../say";

const SHOWN_MS = 5000;
const WITH_UNDO_MS = 8000; // time to read, decide and get there. The library waits while the pointer or the focus is on a message

export function Toasts({ messages }: { messages: readonly Message[] }) {
  return (
    <Toast.Provider timeout={SHOWN_MS} limit={3}>
      <List messages={messages} />
    </Toast.Provider>
  );
}

function List({ messages }: { messages: readonly Message[] }) {
  const { toasts, add, close } = Toast.useToastManager<Message>();
  const shown = useRef(new Set<number>());
  useEffect(() => {
    const now = new Set(messages.map((message) => message.id));
    for (const id of shown.current) if (!now.has(id)) close(String(id));
    for (const message of messages) {
      if (shown.current.has(message.id)) continue;
      add({
        id: String(message.id),
        title: message.text,
        data: message,
        timeout: message.bad ? 0 : message.action ? WITH_UNDO_MS : SHOWN_MS,
        onClose: () => closeMessage(message.id),
      });
    }
    shown.current = now;
  }, [messages, add, close]);

  return (
    <Toast.Portal>
      {/* Read out by the areas in Messages.tsx, so not a second time here. The library hides the close button of a
          stack until it is opened; here all messages are always open. */}
      <Toast.Viewport className="msgs" aria-live="off" aria-label="Messages">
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
