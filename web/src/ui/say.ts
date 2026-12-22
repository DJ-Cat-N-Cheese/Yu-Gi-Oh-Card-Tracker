/** Short messages about what just happened: `say("3 cards moved", { undo })`. Usable everywhere, also outside React. */
export interface Message {
  id: number;
  text: string;
  /** A failure is read out at once and stays until it is closed. */
  bad: boolean;
  action: { label: string; run: () => void } | undefined;
}

interface Options {
  bad?: boolean;
  undo?: () => void;
  action?: Message["action"];
}

let messages: readonly Message[] = [];
let nextId = 1;
const listeners = new Set<() => void>();

function set(next: readonly Message[]): void {
  messages = next;
  listeners.forEach((listener) => listener());
}

export function say(text: string, { bad = false, undo, action = undo && { label: "Undo", run: undo } }: Options = {}): number {
  const id = nextId++;
  set([...messages, { id, text, bad, action }]);
  return id;
}

export function closeMessage(id: number): void {
  if (messages.some((message) => message.id === id)) set(messages.filter((message) => message.id !== id));
}

export const messageStore = {
  subscribe: (listener: () => void) => {
    listeners.add(listener);
    return () => void listeners.delete(listener);
  },
  get: () => messages,
};
