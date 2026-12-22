import { ApiError, ConnectionError, messageOf } from "../api/errors";

export interface NotSaved {
  /** no: nothing was changed. unknown: the answer was lost, or the server cannot say. */
  saved: "no" | "unknown";
  /** Trying again cannot find out more. Somebody has to look, and then to decide. */
  look: boolean;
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

const blobs = new WeakMap<Blob, number>();
let blobCount = 0;

/** Two inputs with the same text are the same change. A file counts by what names it; other binary data by itself. */
export function contentOf(input: unknown): string {
  return JSON.stringify(input, (_, value: unknown) => {
    if (value instanceof File) return ["file", value.name, value.type, value.size, value.lastModified];
    if (value instanceof Blob) {
      if (!blobs.has(value)) blobs.set(value, ++blobCount);
      return ["blob", blobs.get(value)];
    }
    return value instanceof FormData ? [...value.entries()] : value;
  }) ?? "";
}

interface OpenTry<Input> {
  input: Input;
  key: string;
  problem: NotSaved;
}

/**
 * The keys of one form's changes. A key belongs to exactly one content. As long as it is unknown whether a change
 * was saved, its key and its note stay: whatever else is sent, however often it is refused on the way. They go when
 * the server gives the result for this key, or when somebody has looked and decided.
 */
export class Tries<Input> {
  private readonly open = new Map<string, OpenTry<Input>>();

  keyFor(input: Input): string {
    return this.open.get(contentOf(input))?.key ?? newKey();
  }

  failed(input: Input, key: string, error: unknown): NotSaved {
    const content = contentOf(input);
    const problem = this.judge(this.open.get(content)?.problem, error);
    this.open.delete(content); // the latest one is the last
    if (problem.saved === "unknown") this.open.set(content, { input, key, problem });
    return problem;
  }

  /** The result is known, or somebody has looked. */
  settle(input: Input): void {
    this.open.delete(contentOf(input));
  }

  /** The latest change whose result is unknown. */
  unknown(): { input: Input; problem: NotSaved } | undefined {
    return [...this.open.values()].at(-1);
  }

  private judge(before: NotSaved | undefined, error: unknown): NotSaved {
    if (error instanceof ConnectionError) return { saved: "unknown", look: false, text: LOST, error };
    if (!(error instanceof ApiError)) return { saved: "unknown", look: false, text: `${OPEN} (${messageOf(error)})`, error };
    if (error.code === "outcome_unknown") return { saved: "unknown", look: true, text: LOOK, error };
    if (error.status >= 500) return { saved: "unknown", look: false, text: OPEN, error };
    // Refused on the way, for example because the session had ended: that says nothing about the earlier try.
    if (before && !error.answersKey) return { ...before, text: before.look ? LOOK : OPEN, error };
    return { saved: "no", look: false, text: error.status === 401 ? "Not saved, because your session had ended." : `Not saved. ${error.message}`, error };
  }
}
