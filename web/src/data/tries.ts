import { ApiError, ConnectionError, messageOf } from "../api/errors";

export interface NotSaved {
  /** no: nothing was changed. unknown: the answer was lost, or the server cannot say. */
  saved: "no" | "unknown";
  /** Trying again cannot find out more. Somebody has to look, and then to decide. */
  look: boolean;
  /** What the page showed was no longer true, so the same request can never succeed. The page shows the present state. */
  conflict?: boolean;
  /** Refused for what was asked, so that sending the same again cannot help. */
  final?: boolean;
  text: string;
  error: unknown;
}

const LOST = "The connection broke off before the answer came. Trying again is safe: nothing is done twice.";
const OPEN = "It is not known yet whether this was saved. Trying again is safe: nothing is done twice.";
const LOOK = "It is not certain whether this was saved. Look before you do it again.";
/** For a change whose page is gone, and its key with it. */
export const LEFT = "It may already be saved. Look before you do it again.";

/** The server knows the change by this. Not `randomUUID`: browsers have it only with https. */
export function newKey(): string {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

/** Nothing was sent, because it is known that nobody would answer. */
export const NO_CONNECTION: NotSaved = { saved: "no", look: false, text: "No connection. Nothing was changed.", error: undefined };
/** The same while it is still unknown whether an earlier change was saved. Then that is not certain. */
export const NOT_SENT: NotSaved = { ...NO_CONNECTION, text: "No connection. This was not sent." };

/** For a stack the server says how many copies there are now, and for one of many also which card it is. Not who changed it: it can have been this page a moment ago. */
function changedText({ code, current, message, field }: ApiError): string {
  if (code !== "stack_changed" || field?.startsWith("operations.")) return `Not saved. ${message}`;
  const copies = (current as { quantity?: number } | undefined)?.quantity ?? 0;
  // None is like it any more: taken out, or only in another condition or place.
  return copies === 0 ? "Not saved. Look at the copies there are now." : `Not saved. Now ${copies.toLocaleString("en-US")} ${copies === 1 ? "copy" : "copies"}. Try again.`;
}

const FINAL = new Set(["name_taken", "code_taken", "validation_failed", "already_undone", "source_waiting"]);
const CONFLICTS = new Set(["stack_changed", "revision_changed", "session_changed", "item_changed", "state_changed", "storage_missing"]);

const blobs = new WeakMap<Blob, number>();
let blobCount = 0;

/**
 * Two inputs with the same text are the same change. A file counts by what names it; other binary data by itself.
 * What the page showed (`expected_quantity`, `revision`) is no part of the change: it is newer after the first try was saved.
 */
export function contentOf(input: unknown): string {
  return JSON.stringify(input, (name, value: unknown) => {
    if (name === "expected_quantity" || name === "revision") return undefined;
    if (value instanceof File) return ["file", value.name, value.type, value.size, value.lastModified];
    if (value instanceof Blob) {
      if (!blobs.has(value)) blobs.set(value, ++blobCount);
      return ["blob", blobs.get(value)];
    }
    return value instanceof FormData ? [...value.entries()] : value;
  }) ?? "";
}

export const hasFile = (input: unknown): boolean =>
  input instanceof Blob || (input instanceof FormData ? [...input.values()].some(hasFile) : typeof input === "object" && input !== null && Object.values(input).some(hasFile));

function judge(before: NotSaved | undefined, error: unknown): NotSaved {
  if (error instanceof ConnectionError) return { saved: "unknown", look: false, text: LOST, error };
  if (!(error instanceof ApiError)) return { saved: "unknown", look: false, text: `${OPEN} (${messageOf(error)})`, error };
  // operation_pending: the server finishes it by itself, or takes it back.
  if (error.code === "outcome_unknown" || error.code === "operation_pending") return { saved: "unknown", look: true, text: error.reason ? `${LOOK} ${error.message}` : LOOK, error };
  // The key was used, but not for this: the first one may have been saved.
  if (error.code === "idempotency_key_reused") return { saved: "unknown", look: true, text: LOOK, error };
  // On purpose: a source is away, or the disk is full.
  const refused = (error.answersKey && [502, 503, 507].includes(error.status)) || error.nothingSaved;
  if (error.status >= 500 && !refused) return { saved: "unknown", look: false, text: OPEN, error };
  // Refused on the way, for example because the session had ended: that says nothing about the earlier try.
  if (before && !error.answersKey) return { ...before, text: before.look ? LOOK : OPEN, error };
  if (CONFLICTS.has(error.code)) return { saved: "no", look: false, conflict: true, text: changedText(error), error };
  return { saved: "no", look: false, final: FINAL.has(error.code) || (error.code === "conflict" && error.field === "undo_id"), text: error.status === 401 ? "Not saved, because your session had ended." : `Not saved. ${error.message}`, error };
}

/** For a button that saves nothing of yours: "Not saved." would only raise a question. */
export const withoutNotSaved = (text: string): string => {
  const rest = text.replace(/^Not saved[.:,]? /, "");
  return rest.charAt(0).toUpperCase() + rest.slice(1);
};

/** For a change that is only said in a message, after its page was left: `failedText(error, "Not deleted")`. A lost answer is not called a refusal. */
export const failedText = (error: unknown, notDone: string): string => judge(undefined, error).text.replace("Not saved", notDone);

/** One change as it is sent, the first time and every time again. */
export interface Attempt<Input, Send> {
  input: Input;
  key: string;
  send: Send;
}
interface OpenTry<Input, Send> {
  attempt: Attempt<Input, Send>;
  problem: NotSaved;
}

/**
 * The keys of one form's changes. A key belongs to exactly one content. As long as it is unknown whether a change
 * was saved, its key and its note stay: whatever else is sent, however often it is refused on the way. They go when
 * the server gives the result for this key, or when somebody has looked and decided. Until then exactly the first
 * request is repeated, also if the page has newer data by now.
 */
export class Tries<Input, Send = undefined> {
  private readonly open = new Map<string, OpenTry<Input, Send>>();

  attempt(input: Input, send: Send): Attempt<Input, Send> {
    return this.open.get(contentOf(input))?.attempt ?? { input, key: newKey(), send };
  }

  failed(attempt: Attempt<Input, Send>, error: unknown): NotSaved {
    const content = contentOf(attempt.input);
    const problem = judge(this.open.get(content)?.problem, error);
    this.open.delete(content); // the latest one is the last
    if (problem.saved === "unknown") this.open.set(content, { attempt, problem });
    return problem;
  }

  /** Whether the result of this one is unknown. Then only the server can tell, now or later. */
  isOpen(input: Input): boolean {
    return this.open.has(contentOf(input));
  }

  /** The result is known, or somebody has looked. */
  settle(input: Input): void {
    this.open.delete(contentOf(input));
  }

  /** The latest change whose result is unknown. */
  unknown(): { input: Input; problem: NotSaved } | undefined {
    const last = [...this.open.values()].at(-1);
    return last && { input: last.attempt.input, problem: last.problem };
  }
}
