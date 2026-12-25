import { useEffect, useSyncExternalStore } from "react";

import { onConnectionRestored } from "../api/connection";
import { reloadPage } from "./reloadPage";
import { closeMessage, say } from "./say";
import { styled } from "./styled";

const QUIET_MS = 400;
const LONG_MS = 10_000;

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
  // Safari then asks for a file that failed. Chrome never does; there only a new page load helps.
  onConnectionRestored(() => {
    if (!state.failed) return;
    loading = undefined;
    void start();
  });

  function start(): Promise<void> {
    loading ??= styled(load()).then(
      (module) => set({ module, failed: false }),
      () => set({ module: undefined, failed: true }),
    );
    return loading;
  }

  /** One more try after a failure. Whether it is there now. */
  async function again(): Promise<boolean> {
    if (state.failed) loading = undefined;
    await start();
    return state.module !== undefined;
  }

  /** `wanted` fetches it now, instead of whenever somebody calls `start`. */
  function useLater(wanted: boolean): Later<Module> {
    useEffect(() => {
      if (wanted) void start();
    }, [wanted]);
    return useSyncExternalStore(subscribe, get);
  }

  /** The same for windows that somebody has just asked for: says that they are on their way, and what helps if they do not come. */
  function useWindows(wanted: boolean): Later<Module> {
    const later = useLater(wanted);
    const isWaiting = wanted && !later.module && !later.failed;
    useEffect(() => {
      if (!isWaiting) return;
      let message = -1;
      const soon = setTimeout(() => { message = say("Opening …", { stays: true }); }, QUIET_MS);
      const long = setTimeout(() => {
        closeMessage(message);
        message = say("This window is taking long to load.", { stays: true, action: { label: "Reload the page", run: () => void reloadPage() } });
      }, LONG_MS);
      return () => {
        clearTimeout(soon);
        clearTimeout(long);
        closeMessage(message);
      };
    }, [isWaiting]);
    return later;
  }
  return { start, again, useLater, useWindows };
}
