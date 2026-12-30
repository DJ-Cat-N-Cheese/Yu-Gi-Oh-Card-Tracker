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
  /** Keeps what waits in the browser, so that a page that is loaded again or closed still sends it. */
  keep?: Keep;
  /** A picture that was kept waits again. */
  onKept?: (picture: Blob, meta: CaptureMeta) => void;
  /** So many kept pictures were too old to be sent. */
  onTooOld?: (count: number) => void;
  /** A picture was refused for good, and nothing else may show it: its page was left. */
  onKeptRefused?: () => void;
}
export interface Kept {
  id: string;
  picture: Blob;
  meta: CaptureMeta;
  /** `Date.now()` when it was taken. */
  taken: number;
}
export interface Keep {
  all: () => Promise<Kept[]>;
  put: (one: Kept) => Promise<void>;
  delete: (id: string) => Promise<void>;
  /** Whether something is kept, without reading the pictures. */
  any?: () => Promise<boolean>;
}
/** Seconds that new pictures wait for the kept ones of an earlier visit, which go first. */
const RESTORE_S = 2;
/** After a day nobody remembers the card, and it may have been scanned again elsewhere. */
export const KEPT_FOR = 24 * 60 * 60 * 1000;
interface Waiting {
  picture: Promise<Blob>;
  place: Promise<CaptureMeta["place"]>;
  meta: CaptureMeta;
  /** `Date.now()` when it was taken. */
  taken: number;
  pause: number;
  /** From an earlier visit. */
  kept?: boolean;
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
  /** Until the kept pictures of an earlier visit wait again: they go first. */
  private restoring = false;
  private written: Promise<unknown> = Promise.resolve();

  constructor(tools: Tools) {
    this.tools = tools;
    if (!tools.keep) return;
    this.restoring = true;
    const go = () => {
      this.restoring = false;
      void this.sendNext();
    };
    // However long a busy browser takes to hand them out: they are sent then, and only new ones stop waiting for them.
    void tools.keep.all().then((kept) => this.restore(kept)).catch(() => undefined).then(go);
    tools.after(RESTORE_S, go);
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
    const taken = Date.now();
    this.waiting.push({ picture, place, meta, taken, pause: 1 });
    this.keepAll(picture, place, meta, taken);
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
    if (!first || this.sending || this.restoring) return;
    this.sending = true;
    const { meta } = first;
    let pause = 0;
    try {
      const place = await first.place;
      const picture = await first.picture;
      // How long it waited, not at what time: the server's clock may differ. Its line counts from when the card was laid down.
      const waited = Math.floor((Date.now() - first.taken) / 1000);
      const { accepted, reason, item_id: item } = await this.tools.send(picture, { ...meta, ...(place && { place }), ...(waited > 0 && { waited }) });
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
        if (first.kept || !this.listener) this.tools.onKeptRefused?.();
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
    this.write((keep) => keep.delete(id));
  }

  /** At once, and again when it is known where its card goes: the page may be gone before that. */
  private keepAll(picture: Promise<Blob>, place: Waiting["place"], meta: CaptureMeta, taken: number): void {
    if (!this.tools.keep) return;
    const put = (blob: Blob, more?: CaptureMeta["place"]) =>
      this.write((keep) => (this.has(meta.capture_id) ? keep.put({ id: meta.capture_id, picture: blob, meta: { ...meta, ...(more && { place: more }) }, taken }) : Promise.resolve()));
    picture.then((blob) => {
      put(blob);
      return place.then((known) => known && put(blob, known));
    }).catch(() => undefined);
  }

  /** One after the other, so that nothing is kept again after it was deleted. A browser that keeps nothing still sends. */
  private write(run: (keep: Keep) => Promise<void>): void {
    const { keep } = this.tools;
    if (keep) this.written = this.written.then(() => run(keep)).catch(() => undefined);
  }

  private restore(kept: Kept[]): void {
    const old = kept.filter(({ taken }) => Date.now() - taken > KEPT_FOR);
    for (const { id } of old) this.write((keep) => keep.delete(id));
    if (old.length) this.tools.onTooOld?.(old.length);
    const fresh = kept
      .filter((one) => !old.includes(one) && !this.has(one.id))
      .toSorted((a, b) => a.taken - b.taken || a.meta.sequence - b.meta.sequence);
    this.waiting.unshift(...fresh.map(({ picture, meta, taken }) => ({ picture: Promise.resolve(picture), place: Promise.resolve(meta.place), meta, taken, pause: 1, kept: true })));
    for (const { picture, meta } of fresh) this.tools.onKept?.(picture, meta);
    if (fresh.length) this.changed();
  }
}
