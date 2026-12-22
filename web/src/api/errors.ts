import type { components } from "./schema";

type ErrorBody = components["schemas"]["ErrorResponse"];

/** The server refused or failed. `code` is stable; `message` is a sentence for people. */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  /** What the server said, if it said anything. */
  readonly reason: string | undefined;
  /** The input that caused the error, e.g. `password`. */
  readonly field: string | undefined;
  /** Each reason as a sentence, if the server names several. */
  readonly problems: readonly string[];
  /** The present state after a conflict. */
  readonly current: unknown;
  /** Seconds until another try makes sense (`Retry-After`). */
  readonly retryAfter: number | undefined;
  /** This is the result of the change with the `Idempotency-Key` that was sent, also of an earlier try. */
  readonly answersKey: boolean;
  /** The server failed before it changed anything. That says nothing about an earlier try. */
  readonly nothingSaved: boolean;

  constructor(status: number, body: Partial<ErrorBody> | undefined, headers = new Headers()) {
    super((status === 401 ? "Sign in again." : sentence(body?.detail)) ?? `The server answered with error ${status}.`);
    this.name = "ApiError";
    this.status = status;
    this.code = body?.code ?? `http_${status}`;
    this.field = body?.field ?? undefined;
    this.problems = body?.problems ?? [];
    this.current = body?.current ?? undefined;
    const wait = Number(headers.get("Retry-After"));
    this.retryAfter = wait > 0 ? wait : undefined;
    this.reason = sentence(body?.detail);
    this.answersKey = headers.has("Idempotency-Replayed");
    this.nothingSaved = headers.has("X-OpenYuGi-Nothing-Saved");
  }
}

/** The server could not be reached at all. The shell shows this; pages need no message of their own. */
export class ConnectionError extends Error {
  constructor(cause?: unknown) {
    super("OpenYuGi cannot be reached.", { cause });
    this.name = "ConnectionError";
  }
}

function sentence(detail: ErrorBody["detail"] | undefined): string | undefined {
  if (typeof detail === "string") return detail || undefined;
  if (Array.isArray(detail)) return detail.map((issue) => issue.msg).join(". ") || undefined;
  return typeof detail?.message === "string" ? detail.message : undefined;
}

/** Text to show for any thrown value. */
export function messageOf(error: unknown): string {
  return error instanceof ApiError || error instanceof ConnectionError ? error.message : "Something went wrong.";
}
