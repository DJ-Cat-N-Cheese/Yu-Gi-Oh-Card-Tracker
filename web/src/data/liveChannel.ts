import type { QueryClient } from "@tanstack/react-query";

import { api, take } from "../api/client";
import { checkConnection, isConnectionLost } from "../api/connection";
import { LiveChannel, type LiveEvent } from "../api/live";
import { type CollectionChange, refreshAround, takeCollectionChange } from "./collectionChange";
import { toReviewNow } from "./home";
import { collectionKey, type QueryArea } from "./keys";
import { type Job, takeJob } from "./jobs";
import { preferencesQuery } from "./preferences";
import { refresh, refreshAll, reload } from "./refresh";
import { sessionQuery } from "./session";
import { fileRenamed } from "./undo";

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

/** `heard` gets every event, for pages that show something running. */
export function liveChannel(client: QueryClient, heard: (event: LiveEvent) => void): LiveChannel {
  const areas = new Gathered<QueryArea>((changed) => void refresh(client, changed), REFRESH_EVERY_MS);
  function event(news: LiveEvent): void {
    const [topic, file] = [news.topic.split(":", 1)[0]!, news.topic.slice(news.topic.indexOf(":") + 1)];
    if (topic === "changes") areas.add((news.data as { areas: QueryArea[] }).areas);
    else if (topic === "collection") collectionNews(client, file, news);
    else if (topic === "jobs" && takeJob(client, news.data as Job)) areas.add(["jobs"]); // what belongs to it is new
    else if (topic === "scan" && news.type === "session.changed") toReviewNow(client, (news.data as { counts: { needs_review: number } }).counts.needs_review);
    heard(news);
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
      isHidden: () => document.visibilityState === "hidden",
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
    fileRenamed(file, to);
    client.setQueryData(preferencesQuery.queryKey, (old) => (old?.collection === file ? { ...old, collection: to } : old));
    void reload(client, { queryKey: collectionKey(to) });
  }
  if (type === "removed") client.removeQueries({ queryKey: collectionKey(file), type: "inactive" });
  void refreshAround(client);
}
