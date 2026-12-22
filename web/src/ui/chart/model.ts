import { dayNumber, longDate, dayOf, money, percent } from "../../data/money";
import type { PriceEvent, PriceHistory, PriceSeries } from "./types";

/** What the chart shows, worked out from the prices. No drawing here, see geometry.ts. */

export const LONGEST_GAP = 14; // days a line may bridge
const YOUNG_DAYS = 30; // with less euro history than this, the US prices show below

export type RangeDays = 30 | 90 | 365 | 0; // 0: all
export type View = "euro" | "dollar" | "compare";

export interface Point {
  day: number;
  /** First day an average covers. */
  from: number | undefined;
  value: number;
  low: number;
  high: number;
  confidence: "high" | "medium" | "low";
  raw: number | undefined;
}

export interface Line {
  name: string;
  /** Main line, or one of two for comparison. */
  look: "main" | "second" | "third";
  dashed: boolean;
  /** Only a range is known; there is no value to draw or to name. */
  range: boolean;
  points: Point[];
}

export interface Panel {
  unit: string; // a currency, or "%"
  title: string;
  lines: [Line, ...Line[]];
  averages: Point[];
  archived: Point[];
  events: PriceEvent[];
}

export interface Model {
  panels: Panel[];
  /** The newest price of what is shown first. */
  latest: { point: Point; range: boolean; unit: string } | undefined;
  /** Change within the chosen time; only between two single prices. */
  change: { amount: number; since: number } | undefined;
  from: number;
  to: number;
  euroSince: number | undefined;
  /** False hides the choice, e.g. while it is not sure which version a source means. */
  can: { dollar: boolean; compare: boolean; converted: boolean; sources: boolean };
}

export interface Choice {
  range: RangeDays;
  view: View;
  converted: boolean;
  sources: boolean;
}

function pointsOf(series: PriceSeries | undefined): Point[] {
  return (series?.points ?? [])
    .flatMap((point): Point[] => {
      const value = point.value ?? (series?.link_confirmed ? null : point.low); // only a range: nothing shows this value
      return value === null || point.confidence === "none" ? [] : [{
        day: dayNumber(point.date),
        from: point.from_date ? dayNumber(point.from_date) : undefined,
        value,
        low: point.low ?? value,
        high: point.high ?? value,
        confidence: point.confidence ?? "high",
        raw: point.raw ?? undefined,
      }];
    })
    .toSorted((a, b) => a.day - b.day);
}

function line(series: PriceSeries, name: string, look: Line["look"], dashed = false): Line {
  return { name, look, dashed, range: !series.link_confirmed, points: pointsOf(series) };
}

/** Change in percent since the first common day. A price of 0 cannot be a start: nothing is a percentage of it. */
export function inPercent(points: Point[], from: number): Point[] {
  const start = points.findIndex((point) => point.day >= from && point.value > 0);
  const base = points[start]?.value;
  if (base === undefined) return [];
  const share = (value: number) => (value / base - 1) * 100;
  return points.slice(start).map((point) => ({ ...point, value: share(point.value), low: share(point.low), high: share(point.high), confidence: "high" as const, raw: undefined }));
}

export function buildModel(history: PriceHistory, choice: Choice, today: string): Model {
  const find = (currency: string, ...kinds: PriceSeries["kind"][]) => history.series.filter((series) => series.currency === currency && kinds.includes(series.kind) && pointsOf(series).length > 0);
  const euro = find("EUR", "combined")[0] ?? find("EUR", "trend")[0];
  const dollar = find("USD", "combined", "trend")[0];
  const converted = find("EUR", "converted")[0];
  const sources = find("EUR", "trend").filter((series) => series !== euro);
  const averages = find("EUR", "average").filter((series) => series.link_confirmed).flatMap(pointsOf);
  const archived = find("EUR", "archived").filter((series) => series.link_confirmed).flatMap(pointsOf);
  const can = {
    dollar: euro !== undefined && dollar !== undefined,
    compare: Boolean(euro?.link_confirmed && dollar?.link_confirmed),
    converted: Boolean(converted?.link_confirmed && dollar?.link_confirmed),
    sources: sources.length > 0,
  };
  const view = (choice.view === "dollar" && can.dollar) || (choice.view === "compare" && can.compare) ? choice.view : "euro";

  const to = dayNumber(today);
  const euroPoints = pointsOf(euro);
  const dollarPoints = pointsOf(dollar);
  const euroSince = euroPoints[0]?.day;
  const leadsWithDollar = view === "dollar" || !euro;
  const lead = leadsWithDollar ? dollar : euro;
  const leadPoints = leadsWithDollar ? dollarPoints : euroPoints;

  const everything = [...euroPoints, ...dollarPoints, ...archived, ...history.events.map((event) => ({ day: dayNumber(event.date) }))];
  const first = everything.reduce((earliest, { day }) => Math.min(earliest, day), to);
  let from = Math.min(choice.range ? to - choice.range : first, to - 6);

  const panels: Panel[] = [];
  const dollarPanel = (events: PriceEvent[]): Panel[] =>
    dollar ? [{ unit: "USD", title: "US, in dollar", lines: [line(dollar, `US price (${dollar.source})`, "third")], averages: [], archived: [], events }] : [];
  if (view === "compare" && euro && dollar) {
    from = Math.max(from, euroPoints[0]!.day, dollarPoints[0]!.day);
    // Both lines start on the first day that has a usable price of each.
    const start = Math.max(...[euroPoints, dollarPoints].map((points) => points.find((point) => point.day >= from && point.value > 0)?.day ?? to));
    from = Math.min(start, to - 1);
    panels.push({
      unit: "%", title: "Change in percent", averages: [], archived: [], events: [],
      lines: [{ ...line(euro, "Europe", "main"), points: inPercent(euroPoints, start) }, { ...line(dollar, "US", "third", true), points: inPercent(dollarPoints, start) }],
    });
  } else if (view === "dollar") {
    panels.push(...dollarPanel(history.events));
  } else {
    if (euro) {
      const lines: Panel["lines"] = [line(euro, euro.kind === "combined" ? "Combined price" : euro.source, "main")];
      if (choice.sources) lines.push(...sources.map((series) => line(series, series.source, "second")));
      if (choice.converted && can.converted && converted) lines.push(line(converted, "US price in EUR", "third", true));
      panels.push({ unit: "EUR", title: "Europe, in euro", lines, averages, archived, events: history.events });
    }
    if (!euro || to - euroSince! < YOUNG_DAYS) panels.push(...dollarPanel(euro ? [] : history.events));
  }

  const latest = leadPoints.at(-1);
  const shown = leadPoints.filter((point) => point.day >= from);
  const single = lead?.link_confirmed && shown.length > 1;
  return {
    panels,
    latest: latest && lead && { point: latest, range: !lead.link_confirmed, unit: lead.currency },
    change: single ? { amount: shown.at(-1)!.value - shown[0]!.value, since: shown[0]!.day } : undefined,
    from,
    to,
    euroSince: view === "euro" && euro && dollar && to - euroSince! < YOUNG_DAYS ? euroSince : undefined,
    can,
  };
}

/** The shortest time that shows everything there is, at most a year. */
export function firstRange(history: PriceHistory, today: string): RangeDays {
  const days = history.series.flatMap(pointsOf).map((point) => point.day);
  const age = days.length ? dayNumber(today) - Math.min(...days) : 0;
  return age < 29 ? 30 : age < 90 ? 90 : 365;
}

const EVENT_WORDS = { purchase: "Bought", sale: "Sold", opening: "Opened" } as const;
export const eventWord = (type: PriceEvent["type"]): string => EVENT_WORDS[type];

export function eventText({ type, quantity, amount, currency }: PriceEvent): string {
  return `${EVENT_WORDS[type]} ${quantity}${amount === null ? "" : ` for ${money(amount, currency)}${quantity > 1 ? " each" : ""}`}`;
}

export function valueText(point: Point, unit: string, range: boolean): string {
  if (unit === "%") return percent(point.value);
  if (range) return `${money(point.low, unit)} to ${money(point.high, unit)}`;
  const sign = point.confidence === "low" ? "about " : point.confidence === "medium" ? "≈ " : "";
  return sign + money(point.value, unit);
}

/** Every day something is known for, oldest first: the steps of the keyboard and the rows of the table. */
export function daysOf(panels: Panel[], from: number): number[] {
  const days = panels.flatMap((panel) => [...panel.lines.flatMap(({ points }) => points), ...panel.archived].map(({ day }) => day).concat(panel.events.map((event) => dayNumber(event.date))));
  return [...new Set(days)].filter((day) => day >= from).toSorted((a, b) => a - b);
}

export interface DayText {
  value: string;
  day: string;
  more: string[];
}

/**
 * What is known on a day. An event counts only on its own day. `reach` lets a finger or mouse also find events
 * up to that many days away; then the event's own day is named with it.
 */
export function dayText(panel: Panel, day: number, reach = 0): DayText {
  const [main, ...others] = panel.lines;
  const point = main.points.find((candidate) => candidate.day === day);
  const more: string[] = [];
  if (point && !main.range && point.confidence !== "high") more.push(`between ${money(point.low, panel.unit)} and ${money(point.high, panel.unit)}`);
  if (point?.raw !== undefined && point.raw !== point.value && !main.range) more.push(`The source says ${money(point.raw, panel.unit)}`);
  for (const other of others) {
    const same = other.points.find((candidate) => candidate.day === day);
    if (same) more.push(`${other.name} ${valueText(same, panel.unit, other.range)}`);
  }
  for (const old of panel.archived) if (old.day === day) more.push(`Archived price ${money(old.value, panel.unit)}`);
  for (const event of panel.events) {
    const own = dayNumber(event.date);
    if (own === day) more.push(eventText(event));
    else if (Math.abs(own - day) <= reach) more.push(`${eventText(event)} on ${longDate(event.date)}`);
  }
  return { value: point ? valueText(point, panel.unit, main.range) : "No price this day", day: longDate(dayOf(day)), more };
}
