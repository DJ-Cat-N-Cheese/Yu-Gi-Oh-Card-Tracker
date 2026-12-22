import type { components } from "../../api/schema";
import type { CaptureMeta } from "./capture";

type Answer = components["schemas"]["CaptureAnswer"];
export type Refusal = NonNullable<Answer["reason"]>;
export type Stuck = "connection" | "refused" | Refusal | undefined;

interface Tools {
  send: (picture: Blob, meta: CaptureMeta) => Promise<Answer>;
  /** An error that may pass: the same picture is sent again. */
  mayPass: (error: unknown) => boolean;
  /** It is there, or refused for good. `item`: the line of this card, if it has one already. Also while no page listens. */
  onAnswer?: (meta: CaptureMeta, item: string | undefined) => void;
  after: (seconds: number, run: () => void) => void;
}
interface Waiting {
  picture: Promise<Blob>;
  place: Promise<CaptureMeta["place"]>;
  meta: CaptureMeta;
  pause: number;
}
export interface Listener {
  onChange: () => void;
  /** The server has it. `item`: the line of this card, if it has one already. */
  onSent: (id: string, item: string | undefined) => void;
  /** Refused for good, for example too large: another picture may do. */
  onRefused: (id: string) => void;
}

/** More would take a phone's memory. Then the page takes no picture until there is room, and says so. */
export const MOST = 20;
const LONGEST_PAUSE = 10;

/**
 * Pictures on their way to the server, one after the other and each until it is there, always under the same id. So a
 * slow line or a cut one loses no card and counts none twice. Lives as long as the tab, not as long as the scan page:
 * what waits is still sent after somebody went to Review.
 */
export class Outbox {
  stuck: Stuck;
  private waiting: Waiting[] = [];
  private sending = false;
  private listener: Listener | undefined;
  private readonly watchers = new Set<() => void>();
  private round = 0;
  private readonly tools: Tools;

  constructor(tools: Tools) {
    this.tools = tools;
  }

  get count(): number {
    return this.waiting.length;
  }
  get full(): boolean {
    return this.waiting.length >= MOST;
  }
  has(id: string): boolean {
    return this.waiting.some(({ meta }) => meta.capture_id === id);
  }

  /** The page that is open now. */
  tell(listener: Listener | undefined): void {
    this.listener = listener;
  }

  /** Hears when `count` may have changed, on whatever page. */
  watch(watcher: () => void): () => void {
    this.watchers.add(watcher);
    return () => void this.watchers.delete(watcher);
  }

  add(picture: Promise<Blob>, place: Waiting["place"], meta: CaptureMeta): void {
    picture.catch(() => undefined); // looked at when it is its turn
    this.waiting.push({ picture, place, meta, pause: 1 });
    this.changed();
    void this.sendNext();
  }

  /** What was in the way may be gone: do not wait for the end of the pause. */
  go(): void {
    for (const one of this.waiting) one.pause = 1;
    void this.sendNext();
  }

  private async sendNext(): Promise<void> {
    const first = this.waiting[0];
    if (!first || this.sending) return;
    this.sending = true;
    const { meta } = first;
    let pause = 0;
    try {
      const place = await first.place;
      const { accepted, reason, item_id: item } = await this.tools.send(await first.picture, { ...meta, ...(place && { place }) });
      this.stuck = accepted ? undefined : (reason ?? "refused");
      // Whatever the reason, the card was laid down before: its picture stays until the server takes it.
      if (accepted) {
        this.gone(meta.capture_id);
        this.tools.onAnswer?.(meta, item ?? undefined);
        this.listener?.onSent(meta.capture_id, item ?? undefined);
      }
      else pause = first.pause;
    } catch (error) {
      const passes = this.tools.mayPass(error);
      this.stuck = passes ? "connection" : "refused";
      if (passes) pause = first.pause;
      else {
        this.gone(meta.capture_id);
        this.tools.onAnswer?.(meta, undefined);
        this.listener?.onRefused(meta.capture_id);
      }
    } finally {
      this.sending = false;
    }
    this.listener?.onChange();
    this.changed();
    if (pause === 0) return void this.sendNext();
    first.pause = Math.min(LONGEST_PAUSE, pause * 2);
    const round = ++this.round;
    this.tools.after(pause, () => {
      if (round === this.round) void this.sendNext();
    });
  }

  private changed(): void {
    this.watchers.forEach((watcher) => watcher());
  }

  private gone(id: string): void {
    this.waiting = this.waiting.filter(({ meta }) => meta.capture_id !== id);
  }
}
