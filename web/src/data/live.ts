import type { QueryClient } from "@tanstack/react-query";
import { useEffect, useEffectEvent } from "react";

import { isConnectionLost, onConnectionRestored } from "../api/connection";
import type { LiveChannel, LiveEvent } from "../api/live";
import { refreshAll } from "./refresh";
import { sessionQuery, useSession } from "./session";

type Listener = (event: LiveEvent) => void;
const listeners = new Map<string, Set<Listener>>();

/** For pages that show something running, e.g. `useLive("scan", ({ type, data }) => ...)`. What is saved needs no listener. */
export function useLive(topic: "jobs" | "scan" | "openings" | "playtest", listener: Listener): void {
  const latest = useEffectEvent(listener);
  useEffect(() => {
    const own: Listener = (event) => latest(event);
    const all = listeners.get(topic) ?? new Set();
    listeners.set(topic, all.add(own));
    return () => void all.delete(own);
  }, [topic]);
}

const heard = (news: LiveEvent): void => listeners.get(news.topic.split(":", 1)[0]!)?.forEach((listener) => listener(news));

/** As long as somebody is signed in, the page hears of every change. Used once, by the frame, which does not wait for it. */
export function useLiveChannel(client: QueryClient): void {
  const { data: session } = useSession();
  const signedIn = session?.signed_in === true;
  const start = useEffectEvent((channel: LiveChannel) => channel.start(session?.live));
  useEffect(() => {
    if (!signedIn) return;
    let channel: LiveChannel | undefined;
    let ended = false;
    let missing = false;
    import("./liveChannel").then(
      ({ liveChannel }) => {
        if (ended) return;
        channel = liveChannel(client, heard);
        start(channel);
      },
      () => (missing = true),
    );
    const wake = () => {
      if (missing) void refreshAll(client); // without the file there is no news, so the page asks when it is looked at
      else channel?.wake();
    };
    const awake = () => {
      if (document.visibilityState !== "visible") return channel?.hide();
      // A sleeping device can wake without a visibility change. Share any check
      // already in flight and let connection recovery handle an offline server.
      if (!isConnectionLost()) void client.refetchQueries({ queryKey: sessionQuery.queryKey, stale: true }, { cancelRefetch: false });
      wake();
    };
    const restored = onConnectionRestored(wake);
    window.addEventListener("online", awake);
    window.addEventListener("focus", awake);
    window.addEventListener("pageshow", awake);
    document.addEventListener("visibilitychange", awake);
    return () => {
      ended = true;
      channel?.stop();
      restored();
      window.removeEventListener("online", awake);
      window.removeEventListener("focus", awake);
      window.removeEventListener("pageshow", awake);
      document.removeEventListener("visibilitychange", awake);
    };
  }, [client, signedIn]);
}
