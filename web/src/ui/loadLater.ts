import { useEffect, useSyncExternalStore } from "react";

export interface Later<Module> {
  /** Undefined until it is there. */
  module: Module | undefined;
  failed: boolean;
}

/**
 * A file of the app that is loaded after the start. Unlike `React.lazy`, a file that is already there is used at
 * once; React would show its placeholder for 300 ms.
 */
export function loadLater<Module>(load: () => Promise<Module>) {
  let state: Later<Module> = { module: undefined, failed: false };
  let loading: Promise<void> | undefined;
  const listeners = new Set<() => void>();
  const set = (next: Later<Module>) => {
    state = next;
    listeners.forEach((listener) => listener());
  };
  const subscribe = (listener: () => void) => {
    listeners.add(listener);
    return () => void listeners.delete(listener);
  };
  const get = () => state;

  function start(): Promise<void> {
    // A browser does not ask twice for a failed module; only a new page load helps.
    loading ??= load().then(
      (module) => set({ module, failed: false }),
      () => set({ module: undefined, failed: true }),
    );
    return loading;
  }

  /** `wanted` fetches it now, instead of whenever somebody calls `start`. */
  function useLater(wanted: boolean): Later<Module> {
    useEffect(() => {
      if (wanted) void start();
    }, [wanted]);
    return useSyncExternalStore(subscribe, get);
  }
  return { start, useLater };
}
