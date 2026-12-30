/**
 * What the page saw, for the logs on the server (`src/core/field_log.py` there): a change that did not arrive, a card
 * the scanner saw, an error of the page. No names, codes, amounts or addresses. This part only notes; the sending is
 * loaded when there is something to send, so it is not in the first load.
 */
import type { components } from "./schema";

type Event = components["schemas"]["ReportEvent"];
export type Facts = Omit<Event, "kind" | "at">;

export const notes: Event[] = [];
export const left = { out: 0 };
const MOST_KEPT = 200;

const load = () => {
  if (typeof window !== "undefined") void import("./reportSender").then(({ soon }) => soon(), () => undefined);
};

export function note(kind: Event["kind"], facts: Facts = {}): void {
  if (notes.length >= MOST_KEPT) {
    notes.shift();
    left.out++;
  }
  const page = globalThis.location?.pathname;
  notes.push({ ...(page && { page }), ...facts, kind, at: Date.now() });
  load();
}

/** The server answered something: what could not be sent before may go now. */
export const reached = (): void => void (notes.length && load());

const ERRORS = new Set(("Error TypeError RangeError ReferenceError SyntaxError URIError EvalError AggregateError AbortError " +
  "NotAllowedError NotFoundError NotReadableError OverconstrainedError SecurityError QuotaExceededError InvalidStateError DataError " +
  "NetworkError TimeoutError NotSupportedError InternalError ApiError ConnectionError ChunkLoadError").split(" "));

/** The kind of an error and where in our own files it happened; never its text, which can name anything. */
export function errorFacts(error: unknown): Facts {
  const { name = "", stack = "" } = (error ?? {}) as Partial<Error>;
  const [, file, line, column] = /\/assets\/([\w-]+\.js):(\d+):(\d+)/.exec(stack) ?? [];
  return { error: ERRORS.has(name) ? name : "other", ...(file && { file, line: Number(line), column: Number(column) }) };
}
