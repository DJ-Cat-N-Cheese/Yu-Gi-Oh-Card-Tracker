/** Short messages about what just happened: `say("3 cards moved", { undo })`. Usable everywhere, also outside React. */
export interface Message {
  id: number;
  text: string;
  /** A failure is read out at once and stays until it is closed. */
  bad: boolean;
  /** Closes sooner than usual, because nobody has to do anything about it. */
  brief: boolean;
  undo: boolean;
  action: { label: string; run: () => void } | undefined;
}

interface Options {
  bad?: boolean;
  brief?: boolean;
  undo?: (() => void) | undefined;
  action?: Message["action"];
}

const KEPT = "openyugi-messages";
const REPLACED = "A backup was restored, so this page was loaded again";

/** What `keepBad` left before the page was loaded anew. */
function kept(): Message[] {
  try {
    const texts: unknown = JSON.parse(sessionStorage.getItem(KEPT) ?? "[]");
    sessionStorage.removeItem(KEPT);
    return Array.isArray(texts) ? texts.map((text, at) => ({ id: at + 1, text: String(text), bad: text !== REPLACED, brief: false, undo: false, action: undefined })) : [];
  } catch {
    return [];
  }
}

let messages: readonly Message[] = kept();
let nextId = messages.length + 1;
const listeners = new Set<() => void>();

function set(next: readonly Message[]): void {
  messages = next;
  listeners.forEach((listener) => listener());
}

export function say(text: string, { bad = false, brief = false, undo, action = undo && { label: "Undo", run: undo } }: Options = {}): number {
  const id = nextId++;
  set([...messages, { id, text, bad, brief, undo: undo !== undefined, action }]);
  return id;
}

export const isOpen = (id: number): boolean => messages.some((message) => message.id === id);

/** An open message that now stands for one more change. Its time starts again, and it is read out as the newest. */
export function sayInstead(id: number, text: string, undo: () => void): void {
  const old = messages.find((message) => message.id === id);
  if (old) set([...messages.filter((message) => message !== old), { ...old, text, undo: true, action: { label: "Undo", run: undo } }]);
}

export function closeMessage(id: number): void {
  if (isOpen(id)) set(messages.filter((message) => message.id !== id));
}

/** Before the page is loaded anew: what failed is still said afterwards. Its buttons are not, they belong to the page before. */
export function keepBad(): void {
  try {
    sessionStorage.setItem(KEPT, JSON.stringify(messages.filter(({ bad }) => bad).map(({ text }) => text)));
  } catch {} // the browser keeps nothing
}

/** Before the page is loaded anew because its data was replaced. What failed was about the data of before. */
export function keepReplaced(): void {
  try {
    sessionStorage.setItem(KEPT, JSON.stringify([REPLACED]));
  } catch {} // the browser keeps nothing
}

export const messageStore = {
  subscribe: (listener: () => void) => {
    listeners.add(listener);
    return () => void listeners.delete(listener);
  },
  get: () => messages,
};
