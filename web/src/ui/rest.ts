/** Presses that follow each other this fast belong together, so an empty place waits that long after each. */
export const REST_MS = 300;
/** So long an empty place shows at least, when the card went by itself, e.g. after a slow answer. */
export const SEEN_MS = 250;
/** Presses so close to each other are at one place, also when the hand slips. */
const SAME_PLACE_PX = 24;

export interface Point {
  clientX: number;
  clientY: number;
}

export const isNear = (one: Point | undefined, other: Point): boolean =>
  one !== undefined && Math.hypot(one.clientX - other.clientX, one.clientY - other.clientY) <= SAME_PLACE_PX;

/** Says when the places that are kept may close. Only a further press prolongs it; moving the mouse does not. */
export class Rest {
  private at = 0;
  private place: Point | undefined;
  private isDown = false;
  private isKept = false;
  private changedAt = 0;
  private timer: ReturnType<typeof setTimeout> | undefined;
  private readonly close: (rest: Rest) => void;
  /** A mouse is on the list. */
  isOn = false;
  /** Somebody has pressed in the list since its order was last free. */
  hasPressed = false;
  /** The keys of the rows as the list has them now; asked only when the order may be given up. */
  keys: () => readonly string[] = () => [];

  constructor(close: (rest: Rest) => void) {
    this.close = close;
  }

  pressed({ clientX, clientY }: Point): void {
    this.place = { clientX, clientY };
    this.isDown = true;
    this.hasPressed = true;
    this.wait();
  }
  /** Where the last press was. */
  get last(): Point | undefined {
    return this.place;
  }
  released(): void {
    if (!this.isDown) return;
    this.isDown = false;
    this.at = performance.now();
    this.wait();
  }
  sees(keys: () => readonly string[]): void {
    this.keys = keys;
  }
  mouse(isOn: boolean): void {
    this.isOn = isOn;
  }
  freed(): void {
    this.hasPressed = false;
  }
  /** Of the mouse. Going to a neighbour closes nothing: it would glide away while somebody aims at it. */
  moved(buttons: number): void {
    if (buttons === 0) this.released(); // it may have come up somewhere else
  }
  changed(isKept: boolean): void {
    this.isKept = isKept;
    this.changedAt = performance.now();
    this.wait();
  }
  stop(): void {
    clearTimeout(this.timer);
  }

  private wait(): void {
    this.stop();
    if (this.isKept && !this.isDown) this.timer = setTimeout(() => this.close(this), Math.max(this.at + REST_MS, this.changedAt + SEEN_MS) - performance.now());
  }
}
