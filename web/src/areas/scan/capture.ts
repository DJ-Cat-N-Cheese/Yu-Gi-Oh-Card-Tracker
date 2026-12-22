import type { components } from "../../api/schema";
import { PlacementFollower, SharpestPicture, type Step, whiteShare } from "./follow";
import type { Outbox, Stuck } from "./outbox";

type Schemas = components["schemas"];
/** What goes with a picture, as JSON in the form; `CaptureMeta` in `src/api/models_scan.py`. What is not known is left out. */
export interface CaptureMeta {
  capture_id: string;
  device_id: string;
  sequence: number;
  trigger: "auto" | "button" | "file";
  placement?: string;
  covered?: number;
  /** Laid down while this device was scanning: taken also after a pause, or when another device scans by now. */
  camera?: "held";
  /** Where the page says new cards go. */
  place?: { condition: Schemas["ScanDefaults"]["condition"]; storage: string | null };
  at?: number;
  rotation: Rotation;
  /** The running recording for the scanner tests, and the page's clock. */
  recording?: string;
  browser_ms?: number;
}
export type Rotation = Schemas["ScanSettings"]["rotation"];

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
  accepted?: boolean | null;
  reason?: string | null;
  item_id?: string | null;
  more?: boolean;
  after?: number;
  /** A lamp mirrors on the card, so its edition cannot be read. */
  lamp?: boolean;
}

interface Tools {
  outbox: Outbox;
  /** For an event that did not come. */
  ask: (captureId: string) => Promise<Heard>;
  mayPass: (error: unknown) => boolean;
  /** Where new cards go at this moment. Known for sure when the settings of the page are saved; the picture waits for it. */
  place: () => Promise<CaptureMeta["place"]>;
  newId: () => string;
  device: string;
  /** Begins the names of all placements: other pages of this device count from one too. */
  page: string;
  /** The recording a picture of this moment belongs to. */
  mark?: () => Pick<CaptureMeta, "recording" | "browser_ms"> | undefined;
  onChange: (state: CaptureState) => void;
  /** A card was laid down, and no picture of it was of use. */
  onMissed: () => void;
}

export interface CaptureState {
  /** A card was put down and its first picture is on the way or being read. */
  reading: boolean;
  /** Pictures cannot be sent now; those that wait are sent again by themselves. */
  stuck: Stuck;
  /** Pictures that wait here to be sent. */
  waiting: number;
  /** So many that no picture is taken any more. */
  full: boolean;
  /** Rises with every card that is put down. */
  placement: number;
  /** The card whose edition a mirrored lamp hides, as long as the lamp is seen on it. */
  lamp: string | undefined;
}
export const NOTHING_YET: CaptureState = { reading: false, stuck: undefined, waiting: 0, full: false, placement: 0, lamp: undefined };

const ASK_AFTER = 8; // seconds without news about a picture
const BETWEEN = 0.5; // seconds the button waits for a card that is just being laid down
const LAMP_GONE = 0.03; // of the card is still white: no lamp mirrors on it
const LAMP_GONE_FOR = 0.3; // seconds, or a hand in front of the lamp would do
const LAMP_TRIES = 3; // more pictures of one card because its light got better
const KEPT = 50; // earlier placements whose pictures may still be read

/** What became of a card that was laid down. */
interface Laid {
  name: string | undefined;
  /** Pictures of it whose reading is not known yet. */
  open: Set<string>;
  /** One of them was of use. */
  good: boolean;
}

/**
 * Decides which pictures go to the server. Every card that is laid down puts its sharpest picture into the outbox, also
 * when the next one comes at once or the line is slow. The server says whether another picture of the card that still
 * lies there would help. A card without a picture of use is told, never dropped in silence.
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
  /** When the button was pressed; its picture is not taken yet. */
  private pressed: number | undefined;
  private asked: string | undefined;
  private notBefore = 0;
  private laid: Laid | undefined;
  private earlier: Laid[] = [];
  private state: CaptureState = NOTHING_YET;
  private now = 0;
  /** The pictures of the card that lies there now. */
  private latest = new Set<string>();
  /** The picture about which the next news is missing, and since when. */
  private quiet: string | undefined;
  private quietSince = 0;
  /** Share of the card that is white now, and since when that is next to nothing. */
  private white = 0;
  private lampGoneSince: number | undefined;
  private lampTries = 0;

  private handsFree = true;
  private rotation: Rotation = 0;
  private readonly tools: Tools;

  constructor(tools: Tools) {
    this.tools = tools;
    this.pictures = this.empty();
  }

  /** The page is there: from now on it hears what becomes of the pictures. Returns how to leave it. */
  open(): () => void {
    const { outbox } = this.tools;
    outbox.tell({
      onChange: () => this.change({}),
      onSent: () => undefined,
      onRefused: (id) => this.heard({ capture_id: id, state: "done", accepted: false, reason: "refused", more: true, after: 0.5 }),
    });
    this.change({});
    return () => {
      this.finish(this.now);
      outbox.tell(undefined);
      this.pictures.clear();
    };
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
    this.now = now;
    const step = this.follower.add(view.gray);
    if (step.isNew) {
      this.finish(now);
      this.pictures = this.empty();
      // Without an earlier card nobody knows what was covered.
      this.covered = this.placement === 0 ? undefined : step.covered;
      this.placement = step.placement;
      this.laid = { name: `${this.tools.page}${this.round}.${this.placement}`, open: new Set(), good: false };
      this.wanted = this.handsFree;
      this.asked = undefined;
      this.notBefore = 0;
      this.lampTries = 0;
      this.change({ placement: this.placement, reading: this.wanted });
    }
    if (!step.gone) this.lookForLamp(view, step, now);
    // Between two cards a picture belongs to neither: for the one before it would count the next one twice.
    if (this.pressed !== undefined && (!step.gone || now - this.pressed >= BETWEEN)) {
      this.pressed = undefined;
      if (!this.tools.outbox.full) {
        this.wanted = !step.gone;
        this.post(view.shot(), "button", now, step.gone ? undefined : this.laid);
      }
    } else {
      if (this.wanted && step.steady && !step.gone) this.pictures.add(view.shot(), view.sharp(), now);
      this.next(now);
    }
    this.lookAfter(now);
    return step;
  }

  /** The button: whatever the camera shows now. */
  press(): void {
    this.pressed = this.now;
  }

  heard({ capture_id: id, state, accepted = true, reason, item_id: itemId, more = false, after = 0, lamp = false }: Heard, now = this.now): void {
    if (state === "waiting") return;
    const card = [...this.earlier, ...(this.laid ? [this.laid] : [])].find(({ open }) => open.has(id));
    card?.open.delete(id);
    // Nothing that lies there is no lost card, and a picture that could not be read waits for a person.
    if (card && (state === "unread" || accepted || itemId || reason === "no_card")) card.good = true;
    if (card && card !== this.laid) this.settle(card);
    // A picture of no use says nothing about the light, but where no card lies nothing is hidden.
    if (this.isOfThis(id) && state === "done" && (accepted || reason === "no_card")) {
      this.change({ lamp: accepted && lamp && this.white >= LAMP_GONE ? itemId ?? undefined : undefined });
    }
    if (this.asked !== id) return;
    this.asked = undefined;
    this.wanted = state === "done" && more;
    this.notBefore = now + after;
    if (!this.wanted) this.pictures.clear();
    this.change({ reading: this.wanted });
  }

  /** Whether a picture shows the card that lies there now. */
  isOfThis(id: string): boolean {
    return this.laid === undefined || this.latest.has(id);
  }

  /** After a pause, or when another device gave the camera back. The card that lies there is still known. */
  resume(): void {
    this.tools.outbox.go();
  }

  /** Another camera, or the picture was turned: whatever lies there is looked at anew. What waits to be sent stays. */
  restart(): void {
    if (this.laid?.open.size === 0) this.laid = undefined;
    this.wanted = false;
    this.finish(this.now);
    this.follower = new PlacementFollower();
    this.pictures = this.empty();
    this.round++;
    this.placement = 0;
    this.covered = undefined;
    this.pressed = undefined;
    this.asked = undefined;
    this.lampGoneSince = undefined;
    this.change({ reading: false, placement: 0, lamp: undefined });
  }

  /** The card is gone or covered. If another picture of it was wanted, the best one there is goes now; there is no later. */
  private finish(now: number): void {
    const card = this.laid;
    if (!card) return;
    if (this.wanted && !this.asked && !this.tools.outbox.full) {
      const shot = this.pictures.best();
      if (shot) this.post(shot, "auto", now);
    }
    this.pictures.clear();
    this.laid = undefined;
    this.latest = new Set();
    this.earlier = [...this.earlier, card].slice(-KEPT);
    if (this.handsFree || card.open.size > 0) this.settle(card);
  }

  /** An earlier card: once nothing about it is open, either it was read or somebody has to know. */
  private settle(card: Laid): void {
    if (card.open.size > 0) return;
    this.earlier = this.earlier.filter((one) => one !== card);
    if (!card.good) this.tools.onMissed();
  }

  private empty(): SharpestPicture<Shot> {
    return new SharpestPicture<Shot>((shot) => shot.free());
  }

  private change(changes: Partial<Pick<CaptureState, "reading" | "placement" | "lamp">>): void {
    const { stuck, count: waiting, full } = this.tools.outbox;
    const next: CaptureState = { ...this.state, ...changes, stuck, waiting, full };
    if ((Object.keys(next) as (keyof CaptureState)[]).every((key) => next[key] === this.state[key])) return;
    this.state = next;
    this.tools.onChange(next);
  }

  /** The lamp was moved: the hint goes, and the card that still lies there gets another picture. */
  private lookForLamp(view: View, step: Step, now: number): void {
    this.white = whiteShare(view.gray, step.outline);
    if (!this.state.lamp || this.white >= LAMP_GONE) {
      this.lampGoneSince = undefined;
      return;
    }
    this.lampGoneSince ??= now;
    if (now - this.lampGoneSince < LAMP_GONE_FOR) return;
    this.lampGoneSince = undefined;
    const again = this.handsFree && !this.asked && this.lampTries < LAMP_TRIES;
    if (again) {
      this.lampTries++;
      this.pictures.clear();
      this.wanted = true;
      this.notBefore = now;
    }
    this.change({ lamp: undefined, ...(again && { reading: true }) });
  }

  private next(now: number): void {
    if (!this.wanted || this.asked || this.tools.outbox.full || now < this.notBefore) return;
    const shot = this.pictures.take(now);
    if (shot) this.post(shot, "auto", now);
  }

  private post(shot: Shot, trigger: CaptureMeta["trigger"], now: number, card = this.laid): void {
    const id = this.tools.newId();
    const meta: CaptureMeta = {
      capture_id: id, device_id: this.tools.device, sequence: this.sequence++, trigger, camera: "held", at: now, rotation: this.rotation,
      ...(card?.name && { placement: card.name }),
      ...(this.covered !== undefined && { covered: Math.min(1, this.covered) }),
      ...this.tools.mark?.(),
    };
    this.asked = id;
    card?.open.add(id);
    this.latest.add(id);
    this.tools.outbox.add(shot.jpeg().finally(shot.free), this.tools.place(), meta);
    this.change({ reading: true });
  }

  /** News may get lost, also about a card that is gone already. */
  private lookAfter(now: number): void {
    const { outbox } = this.tools;
    const id = (this.earlier[0]?.open.values().next().value as string | undefined) ?? this.asked;
    if (id === undefined || outbox.has(id)) {
      this.quietSince = now;
      return;
    }
    if (id !== this.quiet) {
      this.quiet = id;
      this.quietSince = now;
    }
    if (now - this.quietSince < ASK_AFTER) return;
    this.quietSince = now;
    // Known no more: the next picture of the card says the same.
    this.tools.ask(id).then((news) => this.heard(news), (error: unknown) => {
      if (!this.tools.mayPass(error)) this.heard({ capture_id: id, state: "done", more: true });
    });
  }
}
