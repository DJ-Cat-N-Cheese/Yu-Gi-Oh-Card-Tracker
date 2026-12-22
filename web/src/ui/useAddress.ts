import { useCallback } from "react";
import { type NavigateOptions, useLocation, useSearchParams } from "react-router";

type Change = URLSearchParams | Record<string, string> | ((before: URLSearchParams) => URLSearchParams);

/**
 * The values behind the `?` of the address, and how to change them. The router's own hook hands a change the address of
 * the last drawing; of two quick choices the second would take the first one back. Here a change starts from the
 * address as it is now.
 */
export function useAddress(): [URLSearchParams, (next: Change, options?: NavigateOptions) => void] {
  const [params, setParams] = useSearchParams();
  const { pathname } = useLocation();
  const change = useCallback((next: Change, options?: NavigateOptions) => setParams((drawn) => {
    if (typeof next !== "function") return next;
    return next(window.location.pathname === pathname ? new URLSearchParams(window.location.search) : drawn);
  }, options), [pathname, setParams]);
  return [params, change];
}
