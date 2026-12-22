import type { QueryClient } from "@tanstack/react-query";
import { useEffect, useEffectEvent } from "react";

import { api, take } from "../api/client";
import { checkConnection, isConnectionLost, onConnectionRestored } from "../api/connection";
import { LiveChannel, type LiveEvent } from "../api/live";
import { collectionKey } from "./catalog";
import { type CollectionChange, refreshAround, takeCollectionChange } from "./collectionChange";
import type { QueryArea } from "./keys";
import { preferencesQuery } from "./preferences";
import { refresh, refreshAll, reload } from "./refresh";
import { sessionQuery, useSession } from "./session";

/** An import saves many times a second. Lists that the server makes are loaded at most this often because of it. */
const REFRESH_EVERY_MS = 2_000;

/** The first call runs at once, all later ones within the time together at its end. */
export class Gathered<Item> {
  private readonly waiting = new Set<Item>();
  private timer: ReturnType<typeof setTimeout> | undefined;
  private readonly run: (items: Item[]) => void;
  private readonly everyMs: number;

  constructor(run: (items: Item[]) => void, everyMs: number) {
    this.run = run;
    this.everyMs = everyMs;
  }

  add(items: readonly Item[]): void {
    items.forEach((item) => this.waiting.add(item));
    if (this.timer === undefined) this.flush();
  }

  private flush = (): void => {
    this.timer = undefined;
    if (this.waiting.size === 0) return;
    const items = [...this.waiting];
    this.waiting.clear();
    this.timer = setTimeout(this.flush, this.everyMs);
    this.run(items);
  };
}

type Listener = (event: LiveEvent) => void;
const listeners = new Map<string, Set<Listener>>();

/** For pages that show something running, e.g. `useLive("scan", ({ type, data }) => ...)`. What is saved needs no listener. */
export function useLive(topic: "jobs" | "scan" | "openings", listener: Listener): void {
  const latest = useEffectEvent(listener);
  useEffect(() => {
    const own: Listener = (event) => latest(event);
    const all = listeners.get(topic) ?? new Set();
    listeners.set(topic, all.add(own));
    return () => void all.delete(own);
  }, [topic]);
}

function liveChannel(client: QueryClient): LiveChannel {
  const areas = new Gathered<QueryArea>((changed) => void refresh(client, changed), REFRESH_EVERY_MS);
  function event(news: LiveEvent): void {
    const [topic, file] = [news.topic.split(":", 1)[0]!, news.topic.slice(news.topic.indexOf(":") + 1)];
    if (topic === "changes") areas.add((news.data as { areas: QueryArea[] }).areas);
    else if (topic === "collection") collectionNews(client, file, news);
    listeners.get(topic)?.forEach((listener) => listener(news));
  }
  return new LiveChannel(
    {
      connect: () => new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/api/v1/live`),
      poll: ({ seq, server_id }, topics, signal) =>
        take(api.GET("/api/v1/live/poll", { params: { query: { after: seq, server_id, topics } }, signal })),
      isAway: async () => {
        await checkConnection();
        return isConnectionLost();
      },
    },
    {
      event,
      resync: () => void refreshAll(client),
      refused: () => void client.invalidateQueries({ queryKey: sessionQuery.queryKey }),
    },
  );
}

function collectionNews(client: QueryClient, file: string, { type, data }: LiveEvent): void {
  if (type === "changed") return takeCollectionChange(client, data as CollectionChange);
  // Removed or renamed: whoever has it open goes on with the new name, or with another collection.
  if (type === "renamed") {
    const { file: to } = data as { file: string };
    client.setQueryData(preferencesQuery.queryKey, (old) => (old?.collection === file ? { ...old, collection: to } : old));
    void reload(client, { queryKey: collectionKey(to) });
  }
  if (type === "removed") client.removeQueries({ queryKey: collectionKey(file), type: "inactive" });
  void refreshAround(client);
}

/** As long as somebody is signed in, the page hears of every change. Used once, by the frame. */
export function useLiveChannel(client: QueryClient): void {
  const { data: session } = useSession();
  const signedIn = session?.signed_in === true;
  const start = useEffectEvent((channel: LiveChannel) => channel.start(session?.live));
  useEffect(() => {
    if (!signedIn) return;
    const channel = liveChannel(client);
    start(channel);
    const awake = () => document.visibilityState === "visible" && channel.wake();
    const restored = onConnectionRestored(() => channel.wake());
    window.addEventListener("online", awake);
    document.addEventListener("visibilitychange", awake);
    return () => {
      channel.stop();
      restored();
      window.removeEventListener("online", awake);
      document.removeEventListener("visibilitychange", awake);
    };
  }, [client, signedIn]);
}
