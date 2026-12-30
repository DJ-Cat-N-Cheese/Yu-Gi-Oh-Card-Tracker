import type { Client } from "openapi-fetch";

import { isGatewayFailure, reportConnectionLost } from "./connection";
import { DATA_HEADER, dataHeader, isSameData } from "./dataName";
import { ApiError, ConnectionError } from "./errors";
import { note, reached } from "./report";
import type { paths } from "./schema";

/** The server accepts changes with the session cookie only together with this header. */
export const CLIENT_HEADERS = { "X-OpenYuGi-Client": "web" };

const answered = new Set<() => void>();
/** Called with the answer to a change that this page sent; only such a request has a key of its own. */
export const onOwnAnswer = (listener: () => void): void => void answered.add(listener);

async function trackedFetch(request: Request): Promise<Response> {
  let response: Response;
  try {
    response = await fetch(request);
  } catch (error) {
    if (request.signal.aborted) throw error;
    reportConnectionLost();
    throw new ConnectionError(error);
  }
  if (isGatewayFailure(response)) {
    reportConnectionLost();
    throw new ConnectionError();
  }
  if (!isSameData(response.headers.get(DATA_HEADER))) return new Promise(() => {}); // the page is being loaded anew
  return response;
}

let arrivedAt = 0;
/** When the last piece of an answer arrived, as `performance.now()`. What waits for a slow line should not give up. */
export const lastArrival = (): number => arrivedAt;

async function wholeText(response: Response): Promise<string> {
  const reader = response.body?.getReader();
  if (!reader) return response.text();
  const decoder = new TextDecoder();
  let text = "";
  for (let part = await reader.read(); !part.done; part = await reader.read()) {
    arrivedAt = performance.now();
    text += decoder.decode(part.value, { stream: true });
  }
  return text + decoder.decode();
}

type Values = Record<string, unknown>;
interface Call {
  params?: { path?: Values; query?: Values; header?: Values };
  body?: unknown;
  headers?: HeadersInit;
  signal?: AbortSignal | null;
  /** The browser sends it also when the page is closed. Only for small bodies. */
  keepalive?: boolean;
}

/** `/decks/{name}` with its values. Exported for its test. */
export function addressOf(template: string, { path = {}, query = {} }: { path?: Values; query?: Values } = {}): string {
  const address = template.replace(/\{(\w+)\}/g, (_, name: string) => encodeURIComponent(String(path[name])));
  const search = new URLSearchParams();
  for (const [name, value] of Object.entries(query)) {
    for (const one of Array.isArray(value) ? value : [value]) if (one !== undefined && one !== null) search.append(name, String(one));
  }
  return search.size > 0 ? `${address}?${search}` : address;
}

const send = (method: string) => async (template: string, { params, body, headers, signal = null, keepalive = false }: Call = {}): Promise<Answer<unknown>> => {
  const all = new Headers({ ...CLIENT_HEADERS, ...dataHeader(), ...(params?.header as Record<string, string> | undefined) });
  new Headers(headers).forEach((value, name) => all.set(name, value));
  const isForm = body instanceof FormData; // the browser says itself what it is
  if (body !== undefined && !isForm) all.set("Content-Type", "application/json");
  // With this id a press is found again in the server's log.
  const request = `${Math.random().toString(36).slice(2)}00000000`.slice(0, 12);
  all.set("X-OpenYuGi-Request", request);
  const change = method !== "GET";
  let response: Response;
  let text: string;
  try {
    response = await trackedFetch(
      new Request(new URL(addressOf(template, params), location.origin), {
        method, headers: all, signal, keepalive, body: body === undefined ? null : isForm ? body : JSON.stringify(body),
      }),
    );
    text = await wholeText(response);
  } catch (error) {
    if (change && !signal?.aborted) note("change-lost", { request, method: method as "POST", route: template });
    throw error;
  }
  reached();
  if (all.has("Idempotency-Key")) answered.forEach((listener) => listener());
  if (response.ok) return { data: text ? JSON.parse(text) : undefined, response };
  let error: unknown = text;
  try {
    error = JSON.parse(text);
  } catch {} // a page of a server in between
  if (change) note("change-refused", { request, method: method as "POST", route: template, status: response.status, code: codeOf(error) });
  return { error, response };
};

/**
 * The typed client. The types are those of openapi-fetch; what it does here fits into a few lines, so the library
 * itself is not loaded. Every call goes through `take`, so a failure is always a thrown `ApiError` or
 * `ConnectionError`:
 *
 *     const session = await take(api.GET("/api/v1/session"));
 */
export const api = {
  GET: send("GET"), POST: send("POST"), PUT: send("PUT"), PATCH: send("PATCH"), DELETE: send("DELETE"),
} as unknown as Pick<Client<paths, "application/json">, "GET" | "POST" | "PUT" | "PATCH" | "DELETE">;

function codeOf(error: unknown): string | undefined {
  const code = (error as { code?: unknown } | null)?.code;
  return typeof code === "string" && /^[a-z0-9_]{1,48}$/.test(code) ? code : undefined;
}

interface Answer<T> {
  data?: T;
  error?: unknown;
  response: Response;
}

export async function take<T>(call: Promise<Answer<T>>): Promise<T> {
  const { data, error, response } = await call;
  if (!response.ok) {
    const body = typeof error === "object" && error !== null ? error : undefined;
    throw new ApiError(response.status, body, response.headers);
  }
  return data as T;
}
