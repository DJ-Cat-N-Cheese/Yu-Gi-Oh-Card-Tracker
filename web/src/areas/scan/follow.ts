/**
 * Notices a new card although the camera moves. The same arithmetic as `follow.py` of the scanner core, which is the
 * reference; `follow.test.ts` compares the numbers.
 *
 * The page remembers what the card area looked like and finds that content again in every picture. It is still there
 * (same card, wherever the camera points), part of it is hidden (a hand), or it is gone (another card).
 *
 * A lamp in the hand, its reflection, a shadow or the exposure of the camera change how bright a place is, not what is
 * printed there. So content is compared after every place was set against its own surroundings (`even`).
 */
export const WIDTH = 135;
export const HEIGHT = 240;
const GRID_W = 20;
const GRID_H = 28;
const CELLS = GRID_W * GRID_H;

export type Point = readonly [x: number, y: number];
/** Corners from the upper left, clockwise. */
export type Outline = readonly [Point, Point, Point, Point];
/** Where a card is expected as long as nobody knows better. */
export const GUIDE: Outline = [[16, 18], [119, 18], [119, 168], [16, 168]];

type Pose = readonly [dx: number, dy: number, size: number, turn: number];
const START: Pose = [0, 0, 1, 0];

const clip = (value: number, least: number, most: number) => Math.min(most, Math.max(least, value));
const mean = (values: Float64Array) => values.reduce((sum, value) => sum + value, 0) / values.length;
function median(values: Float64Array): number {
  const sorted = values.toSorted();
  const middle = sorted.length >> 1;
  return sorted.length % 2 ? sorted[middle]! : (sorted[middle - 1]! + sorted[middle]!) / 2;
}

/** 3 x 3 mean. */
function soften(gray: ArrayLike<number>): Float64Array {
  const soft = new Float64Array(WIDTH * HEIGHT);
  for (let y = 0; y < HEIGHT; y++) {
    for (let x = 0; x < WIDTH; x++) {
      let sum = 0;
      for (let dy = -1; dy <= 1; dy++) {
        const row = clip(y + dy, 0, HEIGHT - 1) * WIDTH;
        sum += gray[row + Math.max(0, x - 1)]! + gray[row + x]! + gray[row + Math.min(WIDTH - 1, x + 1)]!;
      }
      soft[y * WIDTH + x] = sum / 9;
    }
  }
  return soft;
}

const AROUND = 10; // cells to each side
/** The mean of the cells around each one of a line. Beyond its ends the last cell goes on. */
function alongLine(from: Float64Array, to: Float64Array, start: number, count: number, apart: number): void {
  const at = (place: number) => from[start + clip(place, 0, count - 1) * apart]!;
  let sum = 0;
  for (let i = -AROUND; i <= AROUND; i++) sum += at(i);
  for (let i = 0; i < count; i++) {
    to[start + i * apart] = sum / (2 * AROUND + 1);
    sum += at(i + AROUND + 1) - at(i - AROUND);
  }
}
function around(cells: Float64Array): Float64Array {
  const rows = new Float64Array(cells.length);
  const means = new Float64Array(cells.length);
  for (let y = 0; y < HEIGHT; y++) alongLine(cells, rows, y * WIDTH, WIDTH, 1);
  for (let x = 0; x < WIDTH; x++) alongLine(rows, means, x, HEIGHT, WIDTH);
  return means;
}

/**
 * What light does not change: each cell against its surroundings, in units of what varies there. A little blurred
 * before, so that a blurred picture still matches a sharp one, and one that was turned is found.
 */
export function even(gray: ArrayLike<number>): Float64Array {
  const soft = soften(soften(gray));
  const middle = around(soft);
  const squares = around(soft.map((value) => value * value));
  return soft.map((value, at) => {
    const mid = middle[at]!;
    return (40 * (value - mid)) / (Math.sqrt(Math.max(0, squares[at]! - mid * mid)) + 3 + 0.05 * mid); // noise of an even place stays small
  });
}

function sample(soft: Float64Array, atX: number, atY: number): number {
  const x = clip(atX, 0, WIDTH - 1.001);
  const y = clip(atY, 0, HEIGHT - 1.001);
  const left = Math.floor(x);
  const top = Math.floor(y);
  const fx = x - left;
  const fy = y - top;
  const at = top * WIDTH + left;
  return (soft[at]! * (1 - fx) + soft[at + 1]! * fx) * (1 - fy) + (soft[at + WIDTH]! * (1 - fx) + soft[at + WIDTH + 1]! * fx) * fy;
}

function alike(a: Float64Array, b: Float64Array): number {
  const meanA = mean(a);
  const meanB = mean(b);
  let ab = 0;
  let aa = 0;
  let bb = 0;
  for (let i = 0; i < a.length; i++) {
    const x = a[i]! - meanA;
    const y = b[i]! - meanB;
    ab += x * y;
    aa += x * x;
    bb += y * y;
  }
  return ab / Math.max(1e-6, Math.sqrt(aa * bb));
}

/** Solves `matrix * x = right` for a small matrix, in place. */
function solve(matrix: number[][], right: number[]): number[] {
  const n = right.length;
  for (let column = 0; column < n; column++) {
    let pivot = column;
    for (let row = column + 1; row < n; row++) if (Math.abs(matrix[row]![column]!) > Math.abs(matrix[pivot]![column]!)) pivot = row;
    [matrix[column], matrix[pivot]] = [matrix[pivot]!, matrix[column]!];
    [right[column], right[pivot]] = [right[pivot]!, right[column]!];
    for (let row = column + 1; row < n; row++) {
      const factor = matrix[row]![column]! / matrix[column]![column]!;
      for (let k = column; k < n; k++) matrix[row]![k]! -= factor * matrix[column]![k]!;
      right[row]! -= factor * right[column]!;
    }
  }
  const x = Array.from({ length: n }, () => 0);
  for (let row = n - 1; row >= 0; row--) {
    let rest = right[row]!;
    for (let k = row + 1; k < n; k++) rest -= matrix[row]![k]! * x[k]!;
    x[row] = rest / matrix[row]![row]!;
  }
  return x;
}

interface Found {
  outline: Outline;
  /** How alike the remembered content and what is there now are, -1 to 1. */
  match: number;
  /** Share of the cells that look different although the rest fits. */
  hidden: number;
  pose: Pose;
}

/** The content of one outline, found again after shift, turn and change of size. All pictures as `even` gives them. */
class Patch {
  readonly contrast: number;
  readonly outline: Outline;
  private readonly centre: Point;
  private readonly x = new Float64Array(CELLS);
  private readonly y = new Float64Array(CELLS);
  private readonly values = new Float64Array(CELLS);
  /** Change of the cells for: shift x, shift y, size, turn, brightness, contrast. */
  private readonly slope: Float64Array[];
  /** Every third cell, for the coarse search. */
  private readonly fewValues: Float64Array;

  constructor(picture: Float64Array, outline: Outline) {
    this.outline = outline;
    const [a, b, c, d] = outline;
    const cx = (a[0] + b[0] + c[0] + d[0]) / 4;
    const cy = (a[1] + b[1] + c[1] + d[1]) / 4;
    this.centre = [cx, cy];
    this.slope = Array.from({ length: 6 }, () => new Float64Array(CELLS));
    for (let row = 0, cell = 0; row < GRID_H; row++) {
      // A little inside the border, so that a loose outline does not remember the table.
      const v = 0.05 + (0.9 * row) / (GRID_H - 1);
      for (let column = 0; column < GRID_W; column++, cell++) {
        const u = 0.06 + (0.88 * column) / (GRID_W - 1);
        const x = (a[0] + u * (b[0] - a[0])) * (1 - v) + (d[0] + u * (c[0] - d[0])) * v - cx;
        const y = (a[1] + u * (b[1] - a[1])) * (1 - v) + (d[1] + u * (c[1] - d[1])) * v - cy;
        const gx = (sample(picture, x + cx + 1, y + cy) - sample(picture, x + cx - 1, y + cy)) / 2;
        const gy = (sample(picture, x + cx, y + cy + 1) - sample(picture, x + cx, y + cy - 1)) / 2;
        this.x[cell] = x;
        this.y[cell] = y;
        this.values[cell] = sample(picture, x + cx, y + cy);
        [gx, gy, gx * x + gy * y, gy * x - gx * y, 1].forEach((value, kind) => (this.slope[kind]![cell] = value));
      }
    }
    const middle = mean(this.values);
    this.values.forEach((value, cell) => (this.slope[5]![cell] = value - middle));
    this.contrast = Math.sqrt(mean(this.values.map((value) => (value - middle) ** 2)));
    this.fewValues = this.values.filter((_, cell) => cell % 3 === 0);
  }

  find(picture: Float64Array, start: Pose = START, reach = 12): Found {
    let best = -2;
    let pose = start;
    const few = new Float64Array(this.fewValues.length);
    for (let sx = -reach; sx <= reach; sx += 3) {
      for (let sy = -reach; sy <= reach; sy += 3) {
        const tried: Pose = [start[0] + sx, start[1] + sy, start[2], start[3]];
        for (let i = 0; i < few.length; i++) few[i] = this.read(picture, tried, i * 3);
        const match = alike(few, this.fewValues);
        if (match > best) [best, pose] = [match, tried];
      }
    }
    const there = new Float64Array(CELLS);
    const look = (at: Pose) => {
      for (let cell = 0; cell < CELLS; cell++) there[cell] = this.read(picture, at, cell);
    };
    // Least squares; cells that fit badly (hand, reflection) lose their say.
    for (let round = 0; round < 8; round++) {
      look(pose);
      const step = this.improve(there);
      // The picture moved by `step` relative to the remembered one: go there with the opposite sign.
      const [dx, dy, size, turn] = pose;
      pose = [
        dx - size * step[0]! + turn * step[1]!,
        dy - size * step[1]! - turn * step[0]!,
        clip(size * (1 - step[2]!) + turn * step[3]!, 0.5, 2),
        clip(turn * (1 - step[2]!) - size * step[3]!, -0.8, 0.8),
      ];
      if (Math.abs(step[0]!) + Math.abs(step[1]!) < 0.02) break;
    }
    look(pose);
    const { gain, offset } = this.light(there);
    const limit = Math.max(12, 0.55 * gain * this.contrast);
    let hidden = 0;
    for (let cell = 0; cell < CELLS; cell++) if (Math.abs(there[cell]! - offset - gain * this.values[cell]!) > limit) hidden++;
    return { outline: this.moved(pose), match: alike(there, this.values), hidden: hidden / CELLS, pose };
  }

  /** From its last place; after a jerk of the hand further around. */
  follow(picture: Float64Array, last: Pose): Found {
    const found = this.find(picture, last);
    if (found.match >= GONE) return found;
    const again = this.find(picture, START, 24);
    return again.match > found.match ? again : found;
  }

  private improve(there: Float64Array): number[] {
    const error = there.map((value, cell) => value - this.values[cell]!);
    const middle = median(error);
    const spread = Math.max(4, 1.5 * median(error.map((value) => Math.abs(value - middle))));
    const weight = error.map((value) => 1 / (1 + ((value - middle) / spread) ** 2));
    const left = this.slope.map((one, i) => this.slope.map((other, k) => {
      let sum = i === k ? 1e-3 : 0;
      for (let cell = 0; cell < CELLS; cell++) sum += one[cell]! * other[cell]! * weight[cell]!;
      return sum;
    }));
    return solve(left, this.slope.map((one) => one.reduce((sum, value, cell) => sum + value * weight[cell]! * error[cell]!, 0)));
  }

  private moved([dx, dy, size, turn]: Pose): Outline {
    const [cx, cy] = this.centre;
    const corner = ([px, py]: Point): Point => {
      const x = px - cx;
      const y = py - cy;
      return [cx + dx + size * x - turn * y, cy + dy + size * y + turn * x];
    };
    const [a, b, c, d] = this.outline;
    return [corner(a), corner(b), corner(c), corner(d)];
  }

  private read(picture: Float64Array, [dx, dy, size, turn]: Pose, cell: number): number {
    const x = this.x[cell]!;
    const y = this.y[cell]!;
    return sample(picture, this.centre[0] + dx + size * x - turn * y, this.centre[1] + dy + size * y + turn * x);
  }

  /** Brightness and contrast of the part that fits: from the better half of the cells. */
  private light(there: Float64Array): { gain: number; offset: number } {
    let gain = 1;
    let offset = median(there.map((value, cell) => value - this.values[cell]!));
    for (let round = 0; round < 3; round++) {
      const error = there.map((value, cell) => Math.abs(value - offset - gain * this.values[cell]!));
      const limit = median(error);
      const a = this.values.filter((_, cell) => error[cell]! <= limit);
      const b = there.filter((_, cell) => error[cell]! <= limit);
      const meanA = mean(a);
      const meanB = mean(b);
      let ab = 0;
      let aa = 0;
      a.forEach((value, i) => {
        ab += (value - meanA) * (b[i]! - meanB);
        aa += (value - meanA) ** 2;
      });
      gain = clip(ab / Math.max(1e-6, aa), 0.3, 3);
      offset = meanB - gain * meanA;
    }
    return { gain, offset };
  }
}

export interface Step {
  /** Goes up when a card was put down. */
  placement: number;
  /** This picture starts a placement: send one. */
  isNew: boolean;
  steady: boolean;
  /** The card of this placement is covered or gone. What the camera shows now may be the next one, which `isNew` says two pictures later. */
  gone: boolean;
  /** Largest hidden share since the last placement. */
  covered: number;
  /** With `isNew`: sure what the movement before it was. */
  began: "moved" | "laid" | undefined;
  /** With `isNew`: how far the card of before lay from there, and how alike it looked; for the logs. */
  seen?: { shift: number; match: number } | undefined;
  outline: Outline;
}

const SAME = 0.8; // surely the same content
const GONE = 0.55; // surely not
const COVERED = 0.3; // hidden share that counts as a hand over the card
const CALM = 0.035; // movement between two pictures, as a share of the outline's height
const CONTRAST = 6; // an empty, even table has nothing to follow

const TILE = 10;
const DETAIL = 6; // gray levels, second difference
const ALIKE = 0.6;
const [LEFT, TOP, RIGHT, BOTTOM] = [GUIDE[0][0], GUIDE[0][1], GUIDE[2][0], GUIDE[2][1]];

/** Whether something is printed in the tile that begins there. */
function hasPrint(gray: ArrayLike<number>, left: number, top: number): boolean {
  let sum = 0;
  for (let y = top; y < top + TILE; y++) {
    for (let x = left; x < left + TILE; x++) {
      const at = y * WIDTH + x;
      sum += Math.abs(gray[at]! * 4 - gray[at - WIDTH]! - gray[at + WIDTH]! - gray[at - 1]! - gray[at + 1]!);
    }
  }
  return sum > DETAIL * TILE * TILE;
}

/**
 * Share of the guide in which something is printed. A hand or an empty table is smooth: under .2 in pictures of real
 * tables and hands, over .37 with any card, also one in shadow.
 */
export function printed(gray: ArrayLike<number>): number {
  let tiles = 0;
  let full = 0;
  for (let y = TOP + 1; y + TILE < BOTTOM; y += TILE) {
    for (let x = LEFT + 1; x + TILE < RIGHT; x += TILE) {
      tiles++;
      if (hasPrint(gray, x, y)) full++;
    }
  }
  return full / tiles;
}

/**
 * Share of the guide that is printed and shows nothing of the pictures `known`, not even a little beside it. `picture`
 * is `even(gray)`, and the known ones are given like that.
 */
export function foreign(gray: ArrayLike<number>, picture: Float64Array, ...known: Float64Array[]): number {
  const beside = [-2, 0, 2];
  let tiles = 0;
  let full = 0;
  for (let y = TOP; y + TILE <= BOTTOM; y += TILE) {
    for (let x = LEFT; x + TILE <= RIGHT; x += TILE) {
      tiles++;
      if (!hasPrint(gray, x + 1, y + 1)) continue;
      const tile = tileOf(picture, x, y);
      if (!known.some((other) => beside.some((dy) => beside.some((dx) => alike(tile, tileOf(other, x + dx, y + dy)) >= ALIKE)))) full++;
    }
  }
  return full / tiles;
}
const tileOf = (soft: Float64Array, left: number, top: number): Float64Array =>
  Float64Array.from({ length: TILE * TILE }, (_, at) => soft[(top + Math.floor(at / TILE)) * WIDTH + left + (at % TILE)]!);

export const CARD_FROM = 0.3;

const NEAR = { match: 0.97, shift: 1.5 }; // as alike and as near: nobody touched it
// After what looked like laying a card down, the card from before may lie there untouched, something only carried over it,
// or a second copy may lie exactly on it: the pictures cannot tell those apart. So within NEAR.shift and at least this
// alike (another card reaches .65) nothing is said.
const LIKE_IT = 0.75;
const SEEN = 0.72; // this card, wherever it is
const CLEAR = 0.9; // at least this alike: nothing lies over it
const A_HAND = 0.1; // strange print: with less, nobody laid a card down
// And with so much somebody did, if neither was seen in no, one, or more pictures. The band of a lamp lies on every card
// alike, so with one few pictures show neither. Fitted on five recordings; a sixth, not used for it, was the only
// independent check.
const A_CARD = { none: 0.5, one: 0.25, more: 0.2 };
const STAYED = 2; // cells: not moved before it was out of sight
const SMOOTH = 0.15; // printed share of the guide: with less, a hand covers everything
const LONGEST = 45; // pictures

/**
 * What happened between two pictures at rest: was the card only moved, or one more laid on it, also if it is the same?
 *
 * The card before is followed forwards and the one that lies there now backwards. A hand that pushes a card leaves most
 * of it in view, so at every moment one of the two is seen. A card that is laid down hides the one below, which does not
 * move, and is itself still tilted, blurred and far away then: for some pictures neither is seen, but print that lies in
 * no picture at rest. If a hand covered everything for a moment, nobody knows what it did there. A card that was lifted
 * or pushed away before it was out of sight may be the one that lies there now, and so may one that lies exactly where it lay.
 * One that lies nearly there and looks alike may be it, or a second copy laid on it: then nothing is said.
 */
class Movement {
  seen: Step["seen"];
  readonly card: Patch;
  private readonly rest: Float64Array;
  private pose = START;
  private pictures: { gray: ArrayLike<number>; picture: Float64Array; match: number }[] = [];
  /** A picture in which it was not seen is gone from the memory. */
  private lost = false;
  /** Out of sight once; and before that no longer where it lay. */
  private gone = false;
  private moved = false;

  constructor(card: Patch, rest: Float64Array) {
    this.card = card;
    this.rest = rest;
  }

  /** `known`: the card in this picture, if it was looked for already. */
  add(gray: ArrayLike<number>, picture: Float64Array, known?: Found): void {
    const found = known ?? this.card.follow(picture, this.pose);
    if (!known && found.match >= GONE) this.pose = found.pose;
    this.gone ||= found.match < GONE;
    this.moved ||= !this.gone && found.match >= SEEN && this.shift(found) > STAYED;
    this.pictures.push({ gray, picture, match: found.match });
    if (this.pictures.length > LONGEST) this.lost ||= this.pictures.shift()!.match < SEEN;
  }

  private shift({ outline }: Found): number {
    return Math.max(...outline.map(([x, y], at) => Math.max(Math.abs(x - this.card.outline[at]![0]), Math.abs(y - this.card.outline[at]![1]))));
  }

  was(now: Patch): Step["began"] {
    const last = this.pictures.at(-1)!.picture;
    const first = this.pictures.findIndex(({ match }) => match < CLEAR);
    let pose = START;
    let unseen = 0;
    let over = 0;
    let strange = 0;
    let smooth = false;
    let together = first < 0; // one picture in which both are seen
    for (const { gray, picture, match } of first < 0 ? [] : this.pictures.slice(first).toReversed()) {
      const found = now.follow(picture, pose);
      if (found.match >= GONE) pose = found.pose;
      const best = Math.max(match, found.match);
      together ||= Math.min(match, found.match) >= GONE;
      if (best >= CLEAR) continue;
      const print = foreign(gray, picture, this.rest, last);
      strange = Math.max(strange, print);
      if (best >= SEEN) continue;
      unseen++;
      over = Math.max(over, print);
      smooth ||= printed(gray) < SMOOTH;
    }
    const found = this.card.find(last, START, 24);
    const shift = this.shift(found);
    this.seen = { shift: Math.round(shift * 100) / 100, match: Math.round(found.match * 100) / 100 };
    if (strange >= (unseen > 0 ? A_CARD.one : A_CARD.none) || (unseen > 1 && over >= A_CARD.more)) {
      const isInPlace = found.match >= LIKE_IT && shift <= NEAR.shift;
      return this.lost || this.moved || smooth || isInPlace ? undefined : "laid";
    }
    if (!this.gone) return "moved"; // followed all the way
    if (this.lost || strange >= A_HAND) return undefined; // nobody knows
    // No picture shows how one became the other: then it may be another card.
    if (unseen === 0) return together || now.find(this.rest, START, 24).match >= GONE ? "moved" : undefined;
    return found.match >= NEAR.match && shift <= NEAR.shift ? "moved" : undefined;
  }
}
const AT_REST = 8; // pictures in which nothing moved

/** Feed it about 15 pictures a second. Send one when `isNew`, then the sharpest steady ones. */
export class PlacementFollower {
  private placement = 0;
  private card: Patch | undefined;
  private pose = START;
  private before: Patch | undefined;
  private calm = 0;
  private changed = true;
  private covered = 0;
  /** Since a card lay still, with nothing in front of it. */
  private movement: Movement | undefined;

  add(gray: ArrayLike<number>): Step {
    const picture = even(gray);
    let steady = false;
    if (this.before) {
      const { outline: old } = this.before;
      const { outline: now, match, hidden } = this.before.find(picture, START, 9);
      const height = Math.hypot(now[3][0] - now[0][0], now[3][1] - now[0][1]);
      const shift = Math.max(...now.map((corner, i) => Math.hypot(corner[0] - old[i]![0], corner[1] - old[i]![1]))) / Math.max(1, height);
      steady = match >= SAME && hidden < 0.12 && shift < CALM;
    }
    this.calm = steady ? this.calm + 1 : 0;
    this.before = new Patch(picture, GUIDE);

    let outline = GUIDE;
    if (this.card) {
      const found = this.card.follow(picture, this.pose);
      if (found.match >= GONE) {
        this.pose = found.pose;
        outline = found.outline;
        this.covered = Math.max(this.covered, found.hidden);
      } else {
        this.covered = 1;
      }
      this.changed ||= this.covered >= COVERED;
      this.movement?.add(gray, picture, this.movement.card === this.card ? found : undefined);
    }
    const isNew = this.changed && this.calm >= 2 && this.before.contrast >= CONTRAST;
    const { covered } = this;
    let began: Step["began"];
    let seen: Step["seen"];
    if (isNew && printed(gray) >= CARD_FROM) { // a hand that lies still is no card
      began = this.movement?.was(this.before);
      seen = this.movement?.seen;
      this.movement = new Movement(this.before, picture);
    } else if (this.movement && !this.changed && this.calm >= AT_REST) {
      this.movement = new Movement(this.before, picture); // better than the first picture, where the hand was still there
    }
    if (isNew) {
      this.placement++;
      this.card = this.before;
      this.pose = START;
      this.changed = false;
      this.covered = 0;
      outline = GUIDE;
    }
    return { placement: this.placement, isNew, steady, gone: this.changed, covered, began, seen, outline };
  }
}

const SHARP_TILE = 16;

/**
 * Detail in a gray picture: mean square of the second difference in each tile, and of these the value that 7 of 10
 * tiles reach, so a hard edge or a reflection does not count for the rest. Moving and unfocused pictures lose detail
 * first, and with it the small print. Compare values of one card only.
 */
export function sharpness(gray: ArrayLike<number>, width: number, height: number): number {
  const across = Math.ceil((width - 2) / SHARP_TILE);
  const sums = new Float64Array(across * Math.ceil((height - 2) / SHARP_TILE));
  const counts = new Float64Array(sums.length);
  for (let y = 1; y < height - 1; y++) {
    for (let x = 1; x < width - 1; x++) {
      const at = y * width + x;
      const tile = Math.floor((y - 1) / SHARP_TILE) * across + Math.floor((x - 1) / SHARP_TILE);
      sums[tile]! += (gray[at]! * 4 - gray[at - width]! - gray[at + width]! - gray[at - 1]! - gray[at + 1]!) ** 2;
      counts[tile]!++;
    }
  }
  const tiles = sums.map((sum, tile) => sum / counts[tile]!).toSorted();
  return tiles[Math.floor(0.3 * (tiles.length - 1))] ?? 0;
}

const WHITE = 248;

/** Share of the card that is burnt out: a lamp mirrors on it. The edge is left out, there may be a white table. */
export function whiteShare(gray: ArrayLike<number>, [a, b, c, d]: Outline): number {
  const steps = 24;
  let white = 0;
  for (let i = 0; i < steps; i++) {
    for (let j = 0; j < steps; j++) {
      const u = 0.06 + (0.88 * (i + 0.5)) / steps;
      const v = 0.06 + (0.88 * (j + 0.5)) / steps;
      const at = (k: 0 | 1) => (1 - v) * ((1 - u) * a[k] + u * b[k]) + v * ((1 - u) * d[k] + u * c[k]);
      const x = Math.round(clip(at(0), 0, WIDTH - 1));
      const y = Math.round(clip(at(1), 0, HEIGHT - 1));
      if (gray[y * WIDTH + x]! >= WHITE) white++;
    }
  }
  return white / steps ** 2;
}

const FIRST_WAIT = 0.12; // seconds
const LONGEST_WAIT = 1.2;
const RISING = 1.1; // against the pictures before
const POOR = 0.5; // against the best one seen

/**
 * Which picture of a placement to send. The first goes out soon, because a soft one is enough for the name. Later ones
 * wait while the camera is still getting sharper, and are always the sharpest not sent yet.
 */
export class SharpestPicture<Picture> {
  private waiting: { sharp: number; picture: Picture }[] = [];
  private since: number | undefined;
  private sent = 0;
  private last = 0;
  private highest = 0;
  private newest: number[] = [];
  private readonly drop: (picture: Picture) => void;
  private readonly keep: number;

  /** `drop` frees a picture that is no longer needed. */
  constructor(drop: (picture: Picture) => void = () => undefined, keep = 4) {
    this.drop = drop;
    this.keep = keep;
  }

  add(picture: Picture, sharp: number, at: number): void {
    this.since ??= at;
    this.waiting.push({ sharp, picture });
    if (this.waiting.length > this.keep) {
      // The least sharp one goes, not the oldest: there are few places, and the good one must not be pushed out.
      const worst = this.waiting.reduce((a, b) => (b.sharp < a.sharp ? b : a));
      this.waiting = this.waiting.filter((one) => one !== worst);
      this.drop(worst.picture);
    }
    this.newest = [...this.newest, sharp].slice(-3);
    this.highest = Math.max(this.highest, sharp);
  }

  /** The next picture to send, or nothing: wait. Ask when the server is free and wants one more. */
  take(now: number): Picture | undefined {
    if (this.since === undefined || this.waiting.length === 0) return undefined;
    const waited = now - (this.sent ? this.last : this.since);
    if (!this.sent && waited < FIRST_WAIT) return undefined;
    const best = this.waiting.reduce((a, b) => (b.sharp > a.sharp ? b : a));
    if (this.sent && waited < LONGEST_WAIT && (this.gettingSharper() || best.sharp < POOR * this.highest)) return undefined;
    this.waiting = this.waiting.filter((one) => one !== best);
    this.sent++;
    this.last = now;
    return best.picture;
  }

  /** The sharpest one that is there: the card is gone, so there is no better one to wait for. */
  best(): Picture | undefined {
    if (this.waiting.length === 0) return undefined;
    const best = this.waiting.reduce((a, b) => (b.sharp > a.sharp ? b : a));
    this.waiting = this.waiting.filter((one) => one !== best);
    return best.picture;
  }

  get isEmpty(): boolean {
    return this.waiting.length === 0;
  }

  clear(): void {
    this.waiting.forEach(({ picture }) => this.drop(picture));
    this.waiting = [];
  }

  private gettingSharper(): boolean {
    const last = this.newest.at(-1)!;
    return last >= this.highest && last > RISING * this.newest[0]!;
  }
}
