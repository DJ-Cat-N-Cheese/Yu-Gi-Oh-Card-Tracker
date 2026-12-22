import type { components } from "../../api/schema";
import { PlacementFollower, SharpestPicture, type Step } from "./follow";

type Schemas = components["schemas"];
/** What goes with a picture, as JSON in the form; `CaptureMeta` in `src/api/models_scan.py`. What is not known is left out. */
export interface CaptureMeta {
  capture_id: string;
  device_id: string;
  sequence: number;
  trigger: "auto" | "button" | "file";
  placement?: string;
  covered?: number;
  /** Where the page says new cards go. */
  place?: { condition: Schemas["ScanDefaults"]["condition"]; storage: string | null };
  at?: number;
  rotation: Rotation;
}
export type Rotation = Schemas["ScanSettings"]["rotation"];
export type Refusal = NonNullable<Schemas["CaptureAnswer"]["reason"]>;

/** One picture of the camera, not encoded yet. */
export interface Shot {
  jpeg: () => Promise<Blob>;
  free: () => void;
}
/** What the camera shows now. The costly parts are only worked out when they are needed. */
export interface View {
  gray: ArrayLike<number>;
  sharp: () => number;
  shot: () => Shot;
}
/** What the server says about a picture, by event or when asked. */
export interface Heard {
  capture_id: string;
  state: "waiting" | "unread" | "done";
  more?: boolean;
  after?: number;
}

interface Tools {
  send: (picture: Blob, meta: CaptureMeta) => Promise<Schemas["CaptureAnswer"]>;
  /** For an event that did not come. */
  ask: (captureId: string) => Promise<Heard>;
  /** An error that may pass: the same picture is sent again. */
  mayPass: (error: unknown) => boolean;
  /** Where new cards go at this moment. Known for sure when the settings of the page are saved; the picture waits for it. */
  place: () => Promise<CaptureMeta["place"]>;
  newId: () => string;
  device: string;
  onChange: (state: CaptureState) => void;
}

export interface CaptureState {
  /** A card was put down and its first picture is on the way or being read. */
  reading: boolean;
  /** Pictures cannot be sent now; the one that waits is sent again by itself. */
  stuck: "connection" | "refused" | Refusal | undefined;
  /** Rises with every card that is put down. */
  placement: number;
}

const ASK_AFTER = 8; // seconds without news about a picture
const LONGEST_PAUSE = 10;
const REPEATED: readonly (Refusal | null | undefined)[] = ["queue_full", "scanner_unavailable"];

/**
 * Decides which pictures go to the server. One is on the way at a time, and the server says whether another one of the
 * same card would help. The next card does not wait for the one before it. A picture that could not be sent waits here
 * and is sent again with the same id, so that no card is lost or counted twice.
 */
export class Capturer {
  private follower = new PlacementFollower();
  private pictures: SharpestPicture<Shot>;
  /** Goes into the name of a placement: after a restart the counter begins again, the names do not. */
  private round = 1;
  private sequence = 0;
  private placement = 0;
  private covered: number | undefined;
  private wanted = false;
  private pressed = false;
  private asked: { id: string; at: number } | undefined;
  private notBefore = 0;
  private outbox: { picture: Promise<Blob>; place: Promise<CaptureMeta["place"]>; meta: CaptureMeta; pause: number }[] = [];
  private sending = false;
  private retryAt = 0;
  private refused = false;
  private state: CaptureState = { reading: false, stuck: undefined, placement: 0 };

  private handsFree = true;
  private rotation: Rotation = 0;
  private readonly tools: Tools;

  constructor(tools: Tools) {
    this.tools = tools;
    this.pictures = this.empty();
  }

  /** `handsFree`: a card that lies still is enough. `rotation`: clockwise, until the picture is upright. */
  setUp(handsFree: boolean, rotation: Rotation): void {
    this.handsFree = handsFree;
    if (rotation === this.rotation) return;
    this.rotation = rotation;
    this.restart();
  }

  /** About 15 times a second. `now` in seconds. */
  look(view: View, now: number): Step {
    const step = this.follower.add(view.gray);
    if (step.isNew) {
      this.pictures.clear();
      this.pictures = this.empty();
      // Without an earlier card nobody knows what was covered.
      this.covered = this.placement === 0 ? undefined : step.covered;
      this.placement = step.placement;
      this.wanted = this.handsFree;
      this.asked = undefined;
      this.notBefore = 0;
      this.change({ placement: this.placement });
    }
    if (this.pressed) {
      this.pressed = false;
      this.wanted = true;
      this.post(view.shot(), "button", now);
    } else {
      if (this.wanted && step.steady) this.pictures.add(view.shot(), view.sharp(), now);
      this.next(now);
    }
    this.lookAfter(now);
    return step;
  }

  /** The button: whatever the camera shows now. */
  press(): void {
    this.pressed = true;
  }

  heard({ capture_id: id, state, more = false, after = 0 }: Heard, now: number): void {
    if (this.asked?.id !== id || state === "waiting") return;
    this.asked = undefined;
    this.wanted = state === "done" && more;
    this.notBefore = now + after;
    if (!this.wanted) this.pictures.clear();
    this.change({ reading: this.wanted });
  }

  /** After a pause. The card that lies there is still known; only if its picture was refused it is looked at anew. */
  resume(): void {
    this.change({ stuck: undefined });
    if (this.refused) this.restart();
  }

  /** Another camera, or the picture was turned: whatever lies there is looked at anew. What waits to be sent stays. */
  restart(): void {
    this.follower = new PlacementFollower();
    this.pictures.clear();
    this.pictures = this.empty();
    this.round++;
    this.placement = 0;
    this.covered = undefined;
    this.wanted = this.pressed = this.refused = false;
    this.asked = undefined;
    this.change({ reading: false, placement: 0 });
  }

  private empty(): SharpestPicture<Shot> {
    return new SharpestPicture<Shot>((shot) => shot.free());
  }

  private change(changes: Partial<CaptureState>): void {
    const next = { ...this.state, ...changes };
    if (next.reading === this.state.reading && next.stuck === this.state.stuck && next.placement === this.state.placement) return;
    this.state = next;
    this.tools.onChange(next);
  }

  private next(now: number): void {
    if (!this.wanted || this.asked || this.outbox.length > 0 || now < this.notBefore) return;
    const shot = this.pictures.take(now);
    if (shot) this.post(shot, "auto", now);
  }

  private post(shot: Shot, trigger: CaptureMeta["trigger"], now: number): void {
    const meta: CaptureMeta = {
      capture_id: this.tools.newId(), device_id: this.tools.device, sequence: this.sequence++, trigger, at: now, rotation: this.rotation,
      ...(this.placement > 0 && { placement: `${this.round}.${this.placement}` }),
      ...(this.covered !== undefined && { covered: Math.min(1, this.covered) }),
    };
    this.asked = { id: meta.capture_id, at: now };
    this.outbox.push({ picture: shot.jpeg().finally(shot.free), place: this.tools.place(), meta, pause: 1 });
    this.change({ reading: true });
    void this.sendNext(now);
  }

  private lookAfter(now: number): void {
    if (this.outbox.length > 0) {
      if (now >= this.retryAt) void this.sendNext(now);
      return;
    }
    if (!this.asked || now - this.asked.at < ASK_AFTER) return;
    const { id } = this.asked;
    this.asked.at = now;
    // Known no more, or no connection: the next picture of the card says the same.
    this.tools.ask(id).then((news) => this.heard(news, now), (error: unknown) => {
      if (!this.tools.mayPass(error)) this.heard({ capture_id: id, state: "done", more: true }, now);
    });
  }

  private async sendNext(now: number): Promise<void> {
    const first = this.outbox[0];
    if (!first || this.sending) return;
    this.sending = true;
    try {
      const place = await first.place;
      const { accepted, reason } = await this.tools.send(await first.picture, { ...first.meta, ...(place && { place }) });
      if (!accepted && REPEATED.includes(reason)) return this.later(first, now, reason!);
      this.sent(first.meta.capture_id, accepted ? undefined : (reason ?? undefined));
      if (!accepted) this.refuse();
    } catch (error) {
      if (this.tools.mayPass(error)) return this.later(first, now, "connection");
      this.sent(first.meta.capture_id, "refused"); // for good, for example too large: another picture may do
      this.heard({ capture_id: first.meta.capture_id, state: "done", more: true, after: 0.5 }, now);
    } finally {
      this.sending = false;
    }
    if (this.outbox.length > 0) void this.sendNext(now);
  }

  private sent(id: string, stuck: CaptureState["stuck"]): void {
    this.outbox = this.outbox.filter(({ meta }) => meta.capture_id !== id);
    this.change({ stuck });
  }

  private refuse(): void {
    this.asked = undefined;
    this.wanted = false;
    this.refused = true;
    this.change({ reading: false });
  }

  private later(first: { pause: number }, now: number, stuck: CaptureState["stuck"]): void {
    this.retryAt = now + first.pause;
    first.pause = Math.min(LONGEST_PAUSE, first.pause * 2);
    this.change({ stuck });
  }
}
