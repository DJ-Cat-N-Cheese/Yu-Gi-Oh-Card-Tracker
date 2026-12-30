import { CLIENT_HEADERS } from "./client";
import { dataHeader } from "./dataName";
import { left, notes } from "./report";

const WAIT_MS = 4000;
const AFTER_A_FAILURE_MS = 60_000;
const BATCH = 50;
const A_MINUTE = 4;

/** Words of the app's addresses. Every other part, such as the name of a deck, is left out. */
const WORDS = new Set(("add card cards catalog collections components decks dev history import merge money more new playtest purchases " +
  "questions review scan sealed sellers sets settings sign-in storage updates results openings duel duels lab").split(" "));
export const pagePattern = (path: string): string => `/${path.split("/").filter(Boolean).map((part) => (WORDS.has(part) ? part : "*")).join("/")}`.slice(0, 60);

const pageId = `${Math.random().toString(36).slice(2)}00000000`.slice(0, 12);
/** The name of the built main file (the build of the browser tests puts "index-" before it), as `web_build()` on the server says it. */
export const buildOf = (src: string): string => /\/assets\/(?:index-)?([\w-]+)\.js/.exec(src)?.[1] ?? "dev";
const build = buildOf(document.querySelector<HTMLScriptElement>("script[type=module]")?.src ?? "");

export function deviceOf(agent: string, touches = 0) {
  const browser = /Firefox|FxiOS/.test(agent) ? "firefox" : /Chrome|Chromium|CriOS|Edg/.test(agent) ? "chromium" : /AppleWebKit/.test(agent) ? "webkit" : "other";
  const system = /iPhone|iPad/.test(agent) || (touches > 1 && /Macintosh/.test(agent)) ? "ios" : /Android/.test(agent) ? "android"
    : /Macintosh/.test(agent) ? "mac" : /Windows/.test(agent) ? "windows" : /Linux/.test(agent) ? "linux" : "other";
  return { browser, system } as const;
}

let timer: ReturnType<typeof setTimeout> | undefined;
let sending = false;
let notBefore = 0;
let sentAt: number[] = [];

/** Send what was noted, a little later, at most a few times a minute. Without the server it waits to be asked again. */
export function soon(wait = WAIT_MS): void {
  if (timer !== undefined || sending || !notes.length) return;
  const now = Date.now();
  sentAt = sentAt.filter((at) => now - at < 60_000);
  const due = Math.max(notBefore, sentAt.length >= A_MINUTE ? sentAt[0]! + 60_000 : 0, now + wait);
  timer = setTimeout(() => void flush(), due - now);
}

export async function flush(): Promise<void> {
  clearTimeout(timer);
  timer = undefined;
  if (sending || !notes.length) return;
  sending = true;
  const events = notes.splice(0, BATCH);
  const dropped = left.out;
  sentAt.push(Date.now());
  try {
    const response = await fetch("/api/v1/app/reports", {
      method: "POST",
      keepalive: true,
      headers: { ...CLIENT_HEADERS, ...dataHeader(), "Content-Type": "application/json" },
      body: JSON.stringify({ page_id: pageId, build, sent: Date.now(), ...deviceOf(navigator.userAgent, navigator.maxTouchPoints), dropped,
        events: events.map((event) => ({ ...event, ...(event.page && { page: pagePattern(event.page) }) })) }),
    });
    if (response.status >= 500 || response.status === 429) throw new Error("later");
    // Anything else is final: a server that does not take it now will not take it later.
    left.out -= dropped;
  } catch {
    notes.unshift(...events);
    notBefore = Date.now() + AFTER_A_FAILURE_MS;
    sending = false;
    return; // asked again by the next note or answer, never in a loop
  }
  sending = false;
  soon();
}

window.addEventListener("pagehide", () => void flush());
