import { dayNumber, dayOf, money, shortDate } from "../../data/money";
import { LONGEST_GAP, type Panel, type Point } from "./model";
import type { PriceEvent } from "./types";

/** Where everything of a panel stands, in pixels. Pure, so that the rules can be tested without a browser. */

const TOP = 14;
const BOTTOM = 26;
const PHONE = 520;
/** A piece of a line that would be shorter than this takes the look of its neighbour. */
const SHORTEST_PIECE = 14;

export interface Piece {
  confidence: Point["confidence"];
  /** Undefined for a range: there is no line to draw. */
  line: string | undefined;
  band: string | undefined;
}

export interface DrawnLine {
  look: "main" | "second" | "third";
  dashed: boolean;
  pieces: Piece[];
  dots: { x: number; y: number }[];
}

export interface Mark {
  type: PriceEvent["type"];
  count: number;
  x: number;
  y: number;
}

export interface Drawing {
  width: number;
  height: number;
  left: number;
  right: number;
  bottom: number;
  yTicks: { y: number; text: string; zero: boolean }[];
  xTicks: { x: number; text: string; anchor: "start" | "middle" | "end" }[];
  gaps: { x: number; width: number }[];
  lines: DrawnLine[];
  averages: { x1: number; x2: number; y: number }[];
  archived: { x: number; y: number }[];
  marks: Mark[];
  x: (day: number) => number;
  y: (value: number) => number;
  dayAt: (x: number) => number;
}

/** Round numbers from below the lowest to above the highest value. */
export function ticks(low: number, high: number, wanted = 4): number[] {
  const rough = (high - low) / wanted;
  const power = 10 ** Math.floor(Math.log10(rough));
  const step = ([1, 2, 2.5, 5, 10].find((factor) => factor * power >= rough) ?? 10) * power;
  const first = Math.floor(low / step + 1e-9);
  const last = Math.ceil(high / step - 1e-9);
  return Array.from({ length: last - first + 1 }, (_, index) => Number(((first + index) * step).toPrecision(12)));
}

/** Points without a gap that is too long, one list for each part. */
export function withoutGaps(points: Point[]): Point[][] {
  const parts: Point[][] = [];
  for (const point of points) {
    const part = parts.at(-1);
    if (part && point.day - part.at(-1)!.day <= LONGEST_GAP) part.push(point);
    else parts.push([point]);
  }
  return parts;
}

const SURE = { low: 0, medium: 1, high: 2 } as const;

/** Parts of the same certainty. Each begins at the end of the one before, so the line has no holes. */
export function byConfidence(points: Point[], pixelsPerDay: number): { confidence: Point["confidence"]; points: Point[] }[] {
  const runs: { confidence: Point["confidence"]; points: Point[] }[] = [];
  for (const point of points) {
    const run = runs.at(-1);
    if (run?.confidence === point.confidence) run.points.push(point);
    else runs.push({ confidence: point.confidence, points: [point] });
  }
  for (let index = 0; index < runs.length && runs.length > 1;) {
    const run = runs[index]!;
    if ((run.points.at(-1)!.day - run.points[0]!.day) * pixelsPerDay >= SHORTEST_PIECE) {
      index += 1;
      continue;
    }
    const first = Math.max(0, index - 1);
    const [a, b] = [runs[first]!, runs[first + 1]!];
    // The less certain look wins: a doubt must not disappear because it was short.
    runs.splice(first, 2, { confidence: SURE[a.confidence] < SURE[b.confidence] ? a.confidence : b.confidence, points: [...a.points, ...b.points] });
    index = 0;
  }
  return runs.map((run, index) => (index === 0 ? run : { ...run, points: [runs[index - 1]!.points.at(-1)!, ...run.points] }));
}

/** The value on a day between two points, for placing an event on the line. */
function valueAt(points: Point[], day: number): number | undefined {
  const before = points.findLast((point) => point.day <= day);
  const after = points.find((point) => point.day >= day);
  if (before && after) {
    if (after.day === before.day) return before.value;
    return after.day - before.day <= LONGEST_GAP ? before.value + ((after.value - before.value) * (day - before.day)) / (after.day - before.day) : undefined;
  }
  return before && day - before.day <= LONGEST_GAP ? before.value : undefined;
}

const path = (points: [number, number][]) => points.map(([px, py], index) => `${index ? "L" : "M"}${px} ${py}`).join("");
const tenth = (value: number) => Math.round(value * 10) / 10;

/** Undefined if nothing of the panel lies in the time shown. */
export function draw(panel: Panel, from: number, to: number, width: number, height: number): Drawing | undefined {
  const inTime = (points: Point[]) => points.filter((point) => point.day >= from && point.day <= to);
  const lines = panel.lines.map((line) => ({ ...line, points: inTime(line.points) }));
  const averages = inTime(panel.averages);
  const archived = inTime(panel.archived);
  const values = [
    ...lines.flatMap((line) => line.points.flatMap((point) => (line.range || point.confidence !== "high" ? [point.low, point.high, ...(line.range ? [] : [point.value])] : [point.value]))),
    ...[...averages, ...archived].map((point) => point.value),
  ];
  if (values.length === 0) return undefined;

  const phone = width < PHONE;
  const inPercent = panel.unit === "%";
  let low = Math.min(...values);
  let high = Math.max(...values);
  const room = (high - low) * 0.12 || Math.abs(high) * 0.08 || 1;
  const steps = ticks(inPercent ? low - room : Math.max(0, low - room), high + room);
  low = steps[0]!;
  high = steps.at(-1)!;
  const tickText = (value: number) => (inPercent ? `${value > 0 ? "+" : value < 0 ? "−" : ""}${Math.abs(value)} %` : money(value, panel.unit).replace(/\.00$/, ""));
  const left = Math.max(...steps.map((value) => tickText(value).length)) * 7 + 12;
  const right = width - (phone ? 10 : 24);
  const bottom = height - BOTTOM;
  const perDay = (right - left) / Math.max(1, to - from);
  const x = (day: number) => tenth(left + (day - from) * perDay);
  const y = (value: number) => tenth(TOP + ((high - value) / (high - low || 1)) * (bottom - TOP));
  const band = (points: Point[]) =>
    // A single day still gets a visible width.
    points.length === 1
      ? `${path([[x(points[0]!.day) - 3, y(points[0]!.high)], [x(points[0]!.day) + 3, y(points[0]!.high)], [x(points[0]!.day) + 3, y(points[0]!.low)], [x(points[0]!.day) - 3, y(points[0]!.low)]])}Z`
      : `${path([...points.map((point): [number, number] => [x(point.day), y(point.high)]), ...points.toReversed().map((point): [number, number] => [x(point.day), y(point.low)])])}Z`;

  const drawn = lines.map((line): DrawnLine => {
    const parts = withoutGaps(line.points);
    if (line.range) {
      return { look: line.look, dashed: false, dots: [], pieces: parts.map((points) => ({ confidence: "low", line: undefined, band: band(points) })) };
    }
    const pieces = parts.filter((points) => points.length > 1).flatMap((points) =>
      byConfidence(points, perDay).map((run): Piece => ({
        confidence: run.confidence,
        line: path(run.points.map((point) => [x(point.day), y(point.value)])),
        band: run.confidence === "high" || line.look !== "main" ? undefined : band(run.points),
      })));
    const dots = line.points.length < 8 ? line.points : parts.filter((points) => points.length === 1).flat();
    return { look: line.look, dashed: line.dashed, pieces, dots: dots.map((point) => ({ x: x(point.day), y: y(point.value) })) };
  });

  const main = lines[0]!;
  return {
    width, height, left, right, bottom, x, y,
    yTicks: steps.map((value) => ({ y: y(value), text: tickText(value), zero: inPercent && value === 0 })),
    xTicks: dayTicks(from, to, phone ? 4 : 6).map(({ day, text }) => ({ x: x(day), text, anchor: x(day) > right - 14 ? "end" : x(day) < left + 14 ? "start" : "middle" })),
    gaps: main.points.flatMap((point, index) => {
      const before = main.points[index - 1];
      return before && point.day - before.day > LONGEST_GAP ? [{ x: x(before.day), width: tenth(x(point.day) - x(before.day)) }] : [];
    }),
    lines: drawn,
    averages: averages.map((point) => ({ x1: Math.max(left, x(point.from ?? point.day)), x2: x(point.day), y: y(point.value) })),
    archived: archived.map((point) => ({ x: x(point.day), y: y(point.value) })),
    marks: marksOf(panel.events, from, to, (day) => {
      const value = main.range ? undefined : valueAt(main.points, day);
      return value === undefined ? bottom - 9 : y(value);
    }, x),
    dayAt: (px) => from + (px - left) / perDay,
  };
}

/** Events of one day stand above each other; several of one kind are one mark with their number. */
function marksOf(events: PriceEvent[], from: number, to: number, placeAt: (day: number) => number, x: (day: number) => number): Mark[] {
  const days = new Map<number, Map<PriceEvent["type"], number>>();
  for (const event of events) {
    const day = dayNumber(event.date);
    if (day < from || day > to) continue;
    const kinds = days.get(day) ?? new Map<PriceEvent["type"], number>();
    kinds.set(event.type, (kinds.get(event.type) ?? 0) + 1);
    days.set(day, kinds);
  }
  return [...days].flatMap(([day, kinds]) => [...kinds].map(([type, count], index) => ({ type, count, x: x(day), y: placeAt(day) - index * 19 })));
}

const monthName = new Intl.DateTimeFormat("en-GB", { month: "short", timeZone: "UTC" });

function dayTicks(from: number, to: number, wanted: number): { day: number; text: string }[] {
  const days = to - from;
  if (days <= 120) {
    const step = Math.max(1, Math.ceil(days / (wanted - 1)));
    return Array.from({ length: Math.floor(days / step) + 1 }, (_, index) => to - index * step).toReversed().map((day) => ({ day, text: shortDate(dayOf(day)) }));
  }
  const step = Math.ceil(days / 30.4 / wanted);
  const end = new Date(`${dayOf(to)}T00:00:00Z`);
  const found: { day: number; text: string }[] = [];
  for (let index = 0; ; index += 1) {
    const month = new Date(Date.UTC(end.getUTCFullYear(), end.getUTCMonth() - index * step, 1));
    const day = dayNumber(month.toISOString());
    if (day < from) return found.toReversed();
    found.push({ day, text: monthName.format(month) + (days > 800 ? ` ${String(month.getUTCFullYear()).slice(2)}` : "") });
  }
}
