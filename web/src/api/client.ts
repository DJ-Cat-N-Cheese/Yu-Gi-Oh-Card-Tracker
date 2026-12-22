import createClient from "openapi-fetch";

import { isGatewayFailure, reportConnectionLost } from "./connection";
import { ApiError, ConnectionError } from "./errors";
import type { paths } from "./schema";

/** The server accepts changes with the session cookie only together with this header. */
export const CLIENT_HEADERS = { "X-OpenYuGi-Client": "web" };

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
  return response;
}

/**
 * The typed client. Every call goes through `take`, so a failure is always a thrown `ApiError` or
 * `ConnectionError`:
 *
 *     const session = await take(api.GET("/api/v1/session"));
 */
export const api = createClient<paths>({ headers: CLIENT_HEADERS, fetch: trackedFetch });

interface Answer<T> {
  data?: T;
  error?: unknown;
  response: Response;
}

export async function take<T>(call: Promise<Answer<T>>): Promise<T> {
  const { data, error, response } = await call;
  if (!response.ok) {
    const body = typeof error === "object" && error !== null ? error : undefined;
    const retryAfter = Number(response.headers.get("Retry-After"));
    throw new ApiError(response.status, body, retryAfter > 0 ? retryAfter : undefined);
  }
  return data as T;
}
