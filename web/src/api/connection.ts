import { useSyncExternalStore } from "react";

import { DATA_HEADER, isSameData } from "./dataName";

/**
 * Whether the server answers. A failed request marks the connection as lost; from then on this
 * module asks the server again until it answers. `navigator.onLine` is not used as the answer:
 * the server is often on the same machine or network and works without the internet.
 */
const FIRST_RETRY_MS = 500;
const LONGEST_RETRY_MS = 10_000;
const PROBE_TIMEOUT_MS = 5_000;
const RESTARTING = "X-OpenYuGi-Restarting";
const WHILE_RESTORING_MS = 1_500; // the text says how far it is
const PROBE_URL = "/api/v1/session"; // answers with or without a session
/** After the browser says "offline", requests may still be answered for a moment. So it is asked again, so many times. */
const ASKED_AGAIN = 5;

type Listener = () => void;

let lost = false;
/** What OpenYuGi says itself while it cannot answer: that it restores a backup, and how far it is. */
let words: string | undefined;
/** Asking the server failed too, so it was not only that one request. */
let confirmed = false;
let probing = false;
let delay = FIRST_RETRY_MS;
let timer: ReturnType<typeof setTimeout> | undefined;
const changed = new Set<Listener>();
const restored = new Set<Listener>();

function setLost(value: boolean): void {
  if (lost === value) return;
  lost = value;
  confirmed = false;
  words = undefined;
  for (const listener of changed) listener();
}

/** The text of an answer that only says that OpenYuGi is not ready. */
async function hear(response: Response): Promise<void> {
  if (!response.headers.has(RESTARTING)) return;
  const said = ((await response.json()) as { detail?: string }).detail;
  if (!said || said === words) return;
  words = said;
  for (const listener of changed) listener();
}

/** After something failed that is no API request, such as loading a page: ask the server whether it is there. */
export async function checkConnection(): Promise<void> {
  if (lost || (await serverAnswers())) return;
  reportConnectionLost();
  confirmed = true;
}

let doubt: ReturnType<typeof setTimeout> | undefined;

/** As long as the browser says it is offline and the server answers all the same: ask again, each time later, and then leave it. */
async function doubted(again = 0): Promise<void> {
  clearTimeout(doubt);
  await checkConnection();
  if (lost || navigator.onLine || again >= ASKED_AGAIN) return;
  clearTimeout(doubt);
  doubt = setTimeout(() => void doubted(again + 1), FIRST_RETRY_MS * 2 ** again);
}

export const isConnectionLost = (): boolean => lost;

/** Whether sending something is pointless now: the last question had no answer either. */
export const isServerAway = (): boolean => confirmed;

export function reportConnectionLost(): void {
  if (lost) return;
  setLost(true);
  delay = FIRST_RETRY_MS;
  schedule();
}

function schedule(): void {
  clearTimeout(timer);
  timer = setTimeout(() => void probe(), delay);
  delay = Math.min(delay * 2, words ? WHILE_RESTORING_MS : LONGEST_RETRY_MS);
}

async function probe(): Promise<void> {
  if (!lost || probing) return;
  probing = true;
  clearTimeout(timer);
  const answered = await serverAnswers();
  probing = false;
  if (!answered) {
    confirmed = true;
    schedule();
    return;
  }
  setLost(false);
  for (const listener of restored) listener();
}

async function serverAnswers(): Promise<boolean> {
  try {
    const response = await fetch(PROBE_URL, { cache: "no-store", signal: AbortSignal.timeout(PROBE_TIMEOUT_MS) });
    if (isGatewayFailure(response)) await hear(response);
    return !isGatewayFailure(response) && isSameData(response.headers.get(DATA_HEADER));
  } catch {
    return false;
  }
}

/** A reverse proxy answers these when OpenYuGi itself does not run. OpenYuGi says itself when it starts again. */
export function isGatewayFailure(response: Response): boolean {
  return [502, 503, 504].includes(response.status) && (!isJson(response) || response.headers.has(RESTARTING));
}

function isJson(response: Response): boolean {
  return response.headers.get("content-type")?.includes("json") ?? false;
}

/** Somebody wants something now, so the next question does not wait. */
export function askAgainNow(): void {
  if (lost) void probe();
}

function probeNow(): void {
  if (lost && document.visibilityState === "visible") void probe();
}

/** Ask at once when the device is back online or the page becomes visible. */
export function watchConnection(): void {
  window.addEventListener("online", probeNow);
  window.addEventListener("offline", () => void doubted());
  document.addEventListener("visibilitychange", probeNow);
}

/** Called each time the server answers again. Returns the function that stops it. */
export function onConnectionRestored(listener: Listener): Listener {
  restored.add(listener);
  return () => restored.delete(listener);
}

function subscribe(listener: Listener): Listener {
  changed.add(listener);
  return () => changed.delete(listener);
}

export function useConnectionLost(): boolean {
  return useSyncExternalStore(subscribe, () => lost);
}

/** Why there is no connection, if OpenYuGi says so itself. */
export function useServerWords(): string | undefined {
  return useSyncExternalStore(subscribe, () => words);
}
