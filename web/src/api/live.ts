import { ApiError } from "./errors";
import type { components } from "./schema";

export type LivePosition = components["schemas"]["LivePosition"];
export type LiveEvent = components["schemas"]["LiveEvent"];

/** Everything, so that a page that opens later cannot have missed the beginning. */
export const TOPICS = ["collection", "changes", "jobs", "scan", "openings", "playtest"];

const FIRST_RETRY_MS = 500;
const LONGEST_RETRY_MS = 10_000;
/** The server says something at least every 20 seconds. */
const SILENCE_MS = 45_000;
const STALE_MS = 25_000;
const TRIES_BEFORE_POLLING = 2;
const NOT_SIGNED_IN = 1008;

export interface LiveHandlers {
  event: (event: LiveEvent) => void;
  /** Events are missing: load again what is on the page. */
  resync: () => void;
  /** The server no longer accepts this session, or refuses the channel: ask it who is signed in. */
  refused: () => void;
}

export interface LiveTools {
  connect: () => WebSocket;
  poll: (position: LivePosition, topics: string[], signal: AbortSignal) => Promise<components["schemas"]["LiveNews"]>;
  /** Asks the server if it is not known to be away. True: there is no connection; `wake` is called when it is back. */
  isAway: () => Promise<boolean>;
  /** Nobody looks at the page. Then it does not ask with waiting requests: a browser opens only six at a time. */
  isHidden: () => boolean;
}

/**
 * Hears from the server what was saved, by anyone. After an interruption it reads on where it stopped. Where a
 * WebSocket does not get through, for example behind some proxies, it asks with waiting requests until the next page load,
 * but only while somebody looks at the page.
 */
export class LiveChannel {
  private position: LivePosition = { server_id: "", seq: 0 };
  private socket: WebSocket | undefined;
  private polling: AbortController | undefined;
  private timer: ReturnType<typeof setTimeout> | undefined;
  private running = false;
  private ready = false;
  private heard = 0;
  private failures = 0;
  private delay = FIRST_RETRY_MS;

  private readonly tools: LiveTools;
  private readonly handlers: LiveHandlers;

  constructor(tools: LiveTools, handlers: LiveHandlers) {
    this.tools = tools;
    this.handlers = handlers;
  }

  /** `position`: where the server was before the page loaded its data. */
  start(position: LivePosition | null | undefined): void {
    this.stop();
    if (position) this.position = position;
    this.running = true;
    this.open();
  }

  stop(): void {
    this.running = false;
    this.hangUp();
  }

  /** The device is awake or online again, or the server answers again. */
  wake(): void {
    if (!this.running || this.polling || (this.ready && Date.now() - this.heard < STALE_MS)) return;
    this.delay = FIRST_RETRY_MS;
    this.open();
  }

  /** Nobody looks at the page any more. A WebSocket stays open, it costs nothing; `wake` goes on where it stopped. */
  hide(): void {
    this.polling?.abort();
    this.polling = undefined;
  }

  private hangUp(): void {
    clearTimeout(this.timer);
    const socket = this.socket;
    this.socket = undefined; // first: its close event must not count any more
    this.ready = false;
    socket?.close();
    this.polling?.abort();
    this.polling = undefined;
  }

  private open(): void {
    this.hangUp();
    if (this.failures >= TRIES_BEFORE_POLLING) return void this.poll();
    const socket = this.tools.connect();
    this.socket = socket;
    this.watch();
    socket.addEventListener("open", () => socket.send(JSON.stringify({ subscribe: TOPICS, resume: this.position })));
    socket.addEventListener("message", ({ data }) => {
      if (socket === this.socket) this.receive(JSON.parse(data as string) as LiveEvent);
    });
    socket.addEventListener("close", ({ code }) => {
      if (socket === this.socket) void this.lost(code);
    });
  }

  /** A connection can end without a word, for example when a laptop sleeps. */
  private watch(): void {
    clearTimeout(this.timer);
    this.timer = setTimeout(() => {
      this.hangUp();
      void this.lost();
    }, SILENCE_MS);
  }

  private receive(event: LiveEvent): void {
    this.heard = Date.now();
    this.watch();
    if (event.topic === "live") {
      this.position = { server_id: (event.data as LivePosition).server_id, seq: event.seq };
      this.ready = true;
      this.failures = 0;
      this.delay = FIRST_RETRY_MS;
      if (event.type === "resync") this.handlers.resync();
      return;
    }
    this.position = { ...this.position, seq: event.seq };
    this.handlers.event(event);
  }

  private async lost(code?: number): Promise<void> {
    const worked = this.ready;
    this.hangUp();
    if (code === NOT_SIGNED_IN) this.handlers.refused();
    if ((await this.tools.isAway()) || !this.running || this.socket || this.polling) return;
    if (!worked) this.failures++;
    this.later();
  }

  private later(): void {
    clearTimeout(this.timer);
    this.timer = setTimeout(() => this.open(), this.delay);
    this.delay = Math.min(this.delay * 2, LONGEST_RETRY_MS);
  }

  private async poll(): Promise<void> {
    if (this.tools.isHidden()) return;
    const polling = new AbortController();
    this.polling = polling;
    try {
      while (!polling.signal.aborted) {
        const news = await this.tools.poll(this.position, TOPICS, polling.signal);
        if (polling.signal.aborted) return;
        this.position = { server_id: news.server_id, seq: news.seq };
        this.delay = FIRST_RETRY_MS;
        if (news.resync) this.handlers.resync();
        news.events.forEach(this.handlers.event);
      }
    } catch (error) {
      if (polling.signal.aborted) return;
      this.polling = undefined;
      if (error instanceof ApiError && error.status === 401) this.handlers.refused();
      if (!(await this.tools.isAway()) && this.running && !this.polling) this.later();
    }
  }
}
