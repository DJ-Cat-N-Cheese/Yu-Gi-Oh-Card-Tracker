/** Presses that follow each other this fast belong together, so an empty place waits that long after each. */
export const REST_MS = 300;
/** So long an empty place shows at least, when the card went by itself, e.g. after a slow answer. */
export const SEEN_MS = 250;
/** The mouse is clearly away when it is so far outside of what was pressed. A hand that slips is not. */
const AWAY_PX = 12;

interface Point {
  clientX: number;
  clientY: number;
}
type Box = Pick<DOMRect, "left" | "right" | "top" | "bottom">;

/** Says when the places that are kept may close. Only a further press prolongs it; moving the mouse does not. */
export class Rest {
  private at = 0;
  private box: Box | undefined;
  private isDown = false;
  private isKept = false;
  private changedAt = 0;
  private timer: ReturnType<typeof setTimeout> | undefined;
  private readonly close: () => void;

  constructor(close: () => void) {
    this.close = close;
  }

  /** `box`: the row or tile that was pressed, or the empty place of it. */
  pressed(box: Box): void {
    this.box = box;
    this.isDown = true;
    this.wait();
  }
  released(): void {
    if (!this.isDown) return;
    this.isDown = false;
    this.at = performance.now();
    this.wait();
  }
  /** Of the mouse. */
  moved({ clientX: x, clientY: y, buttons }: Point & { buttons: number }): void {
    if (buttons !== 0 || !this.box) return;
    if (this.isDown) this.released(); // it came up somewhere else
    const { left, right, top, bottom } = this.box;
    if (x < left - AWAY_PX || x > right + AWAY_PX || y < top - AWAY_PX || y > bottom + AWAY_PX) this.away();
  }
  away(): void {
    this.box = undefined;
    this.stop();
    this.close();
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
    if (this.isKept && !this.isDown) this.timer = setTimeout(this.close, Math.max(this.at + REST_MS, this.changedAt + SEEN_MS) - performance.now());
  }
}
