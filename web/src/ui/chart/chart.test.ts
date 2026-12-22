import { describe, expect, it } from "vitest";

import { dayNumber, dayOf } from "../../data/money";
import { byConfidence, draw, ticks, withoutGaps } from "./geometry";
import { buildModel, type Choice, dayText, daysOf, firstRange, inPercent, valueText } from "./model";
import { SAMPLE_TODAY as TODAY, sampleHistory as history, samplePoint as point, sampleSeries as series } from "./samples";

const CHOICE: Choice = { range: 365, view: "euro", converted: false, sources: false };
const end = dayNumber(TODAY);
const build = (data: ReturnType<typeof history>, choice: Partial<Choice> = {}) => buildModel(data, { ...CHOICE, ...choice }, TODAY);
const days = (count: number, value = 10) => Array.from({ length: count }, (_, index) => point(count - 1 - index, value + index));
const usd = (more = {}) => series({ id: "usd", currency: "USD", kind: "trend", source: "B", points: days(60), ...more });
const converted = (more = {}) => series({ id: "conv", kind: "converted", points: days(60), ...more });

const rowOf = (...values: number[]) => values.map((value, index) => ({ day: index, from: undefined, value, low: value, high: value, confidence: "high" as const, raw: undefined }));

const on = (day: number, confidence: "high" | "medium" | "low" = "high") => ({ day, from: undefined, value: 1, low: 1, high: 1, confidence, raw: undefined });

describe("a link that is not confirmed (N-01)", () => {
  const ranged = [point(3, 10, { low: 5, high: 30 }), point(2, 11, { low: 6, high: 31 }), point(0, 12, { low: 6, high: 32 })];

  it.each([["main euro", 0], ["dollar", 1], ["converted", 2]] as const)("draws the %s series only as a range", (_, index) => {
    const all = [series({ points: days(60) }), usd(), converted()];
    all[index] = { ...all[index]!, link_confirmed: false, points: ranged };
    const model = build(history(all), index === 1 ? { view: "dollar" } : { converted: true });
    const panel = model.panels[0]!;
    const line = panel.lines.find((candidate) => candidate.range);
    if (index === 2) return expect(line).toBeUndefined(); // it is not offered at all
    const drawn = draw(panel, model.from, model.to, 700, 245)!.lines[panel.lines.indexOf(line!)]!;
    expect(drawn.pieces.every((piece) => piece.line === undefined && piece.band)).toBe(true);
    expect(drawn.dots).toEqual([]);
    expect(dayText(panel, end).value).toBe(index === 1 ? "$6.00 to $32.00" : "€6.00 to €32.00");
    expect(model.change).toBeUndefined();
  });

  it("switches off what would compare a price nobody knows", () => {
    expect(build(history([series({ points: days(60) }), usd(), converted()])).can).toMatchObject({ compare: true, converted: true });
    for (const open of [[series({ points: days(60), link_confirmed: false }), usd()], [series({ points: days(60) }), usd({ link_confirmed: false })]]) {
      const model = build(history([...open, converted()]), { view: "compare" });
      expect(model.can.compare).toBe(false);
      expect(model.panels[0]!.unit).toBe("EUR");
    }
    expect(build(history([series({ points: days(60) }), usd({ link_confirmed: false }), converted()]), { converted: true }).can.converted).toBe(false);
  });

  it("also as a source line, as average and as single price", () => {
    const model = build(history([
      series({ points: days(60) }), series({ id: "a", kind: "trend", source: "A", link_confirmed: false, points: ranged }),
      series({ id: "avg", kind: "average", link_confirmed: false, points: ranged }), series({ id: "old", kind: "archived", link_confirmed: false, points: ranged }),
    ]), { sources: true });
    expect(model.panels[0]!.lines[1]!.range).toBe(true);
    expect([model.panels[0]!.averages, model.panels[0]!.archived]).toEqual([[], []]);
    expect(dayText(model.panels[0]!, end).more).toContain("A €6.00 to €32.00");
  });
});

describe("events", () => {
  const bought = { date: dayOf(end - 5), type: "purchase" as const, quantity: 2, amount: 3, currency: "EUR" };
  const panel = build(history([series({ points: days(60) })], [bought])).panels[0]!;

  it("are named on their own day only (N-02)", () => {
    expect(dayText(panel, end - 5).more).toEqual(["Bought 2 for €3.00 each"]);
    expect(dayText(panel, end - 4).more).toEqual([]);
  });
  it("name their day when a finger is near them", () => {
    expect(dayText(panel, end - 4, 2).more).toEqual(["Bought 2 for €3.00 each on 17 December 2026"]);
    expect(dayText(panel, end - 1, 2).more).toEqual([]);
  });
  it("on a day without a price are a step of their own and stand at the bottom", () => {
    const model = build(history([series({ points: [point(50, 5), point(0, 6)] })], [{ ...bought, date: dayOf(end - 25) }]));
    expect(daysOf(model.panels, model.from)).toEqual([end - 50, end - 25, end]);
    expect(dayText(model.panels[0]!, end - 25).value).toBe("No price this day");
    const drawing = draw(model.panels[0]!, model.from, model.to, 700, 245)!;
    expect(drawing.marks[0]!.y).toBe(drawing.bottom - 9);
  });
  it("of one day stand above each other", () => {
    const model = build(history([series({ points: days(60) })], [bought, bought, { ...bought, type: "sale" }]));
    const marks = draw(model.panels[0]!, model.from, model.to, 700, 245)!.marks;
    expect(marks.map(({ type, count }) => [type, count])).toEqual([["purchase", 2], ["sale", 1]]);
    expect(marks[0]!.y - marks[1]!.y).toBe(19);
  });
});

describe("percent", () => {
  it("never starts from a price of 0 (N-08)", () => {
    expect(inPercent(rowOf(0, 0, 4, 5), 0).map(({ day, value }) => [day, value])).toEqual([[2, 0], [3, 25]]);
    expect(inPercent(rowOf(0, 0), 0)).toEqual([]);
  });
  it("starts both lines on the first day both can start", () => {
    const model = build(history([series({ points: [point(20, 0), point(10, 5), point(0, 10)] }), usd({ points: [point(40, 3), point(10, 4), point(0, 6)] })]), { view: "compare" });
    expect(model.panels[0]!.lines.map((line) => line.points.map(({ value }) => Math.round(value)))).toEqual([[0, 100], [0, 50]]);
  });
});

describe("which panels", () => {
  it("shows US prices below while there are few euro prices, each with its own currency", () => {
    const model = build(history([series({ points: days(9) }), usd()]));
    expect(model.panels.map((panel) => panel.unit)).toEqual(["EUR", "USD"]);
    expect(model.euroSince).toBe(end - 8);
    expect(build(history([series({ points: days(40) }), usd()])).panels.map((panel) => panel.unit)).toEqual(["EUR"]);
    expect(build(history([usd()])).latest).toMatchObject({ unit: "USD" });
  });
  it("starts with the shortest time that shows everything", () => {
    expect([5, 60, 400].map((count) => firstRange(history([series({ points: days(count) })]), TODAY))).toEqual([30, 90, 365]);
  });
  it("draws nothing if there is no price in the time chosen", () => {
    const model = build(history([series({ points: [point(200, 5)] })]), { range: 30 });
    expect(draw(model.panels[0]!, model.from, model.to, 700, 245)).toBeUndefined();
    expect(model.latest?.point.value).toBe(5);
  });
  it("shows the range, and no line, as long as the version is not known", () => {
    const model = build(history([series({ link_confirmed: false, points: [{ ...point(1, 1), value: null, low: 2, high: 50 }] })]));
    expect(model.latest).toMatchObject({ range: true, point: { low: 2, high: 50 } });
    expect(draw(model.panels[0]!, model.from, model.to, 700, 245)!.lines[0]!.pieces.every((piece) => piece.line === undefined && piece.band)).toBe(true);
  });
  it("takes a price without a statement about its confidence as it is", () => {
    expect(build(history([usd({ points: [{ ...point(1, 4), confidence: null }] })])).latest!.point.confidence).toBe("high");
  });
  it("leaves out points without a value", () => {
    expect(build(history([series({ points: [{ ...point(1, 1), value: null }, point(2, 3, { confidence: "none" })] })])).latest).toBeUndefined();
  });
});

describe("the line", () => {
  it("ends at a gap of more than 14 days", () => {
    expect(withoutGaps([on(0), on(14), on(29)]).map((part) => part.length)).toEqual([2, 1]);
  });
  it("changes its look with the certainty, without holes", () => {
    const runs = byConfidence([on(0), on(10), on(11, "low"), on(20, "low")], 10);
    expect(runs.map(({ confidence, points }) => [confidence, points[0]!.day])).toEqual([["high", 0], ["low", 10]]);
  });
  it("does not hide a doubt that was short", () => {
    expect(byConfidence([on(0), on(10), on(11, "low"), on(12), on(30)], 1).some((run) => run.confidence === "low")).toBe(true);
  });
  it("has round numbers at the side", () => {
    expect(ticks(9.4, 21.2)).toEqual([5, 10, 15, 20, 25]);
    expect(ticks(0, 0.3)).toEqual([0, 0.1, 0.2, 0.3]);
  });
});

it("says how sure a price is", () => {
  const base = { day: 1, from: undefined, value: 3, low: 2, high: 4, raw: undefined };
  expect((["high", "medium", "low"] as const).map((confidence) => valueText({ ...base, confidence }, "EUR", false))).toEqual(["€3.00", "≈ €3.00", "about €3.00"]);
  expect(valueText({ ...base, confidence: "high" }, "USD", true)).toBe("$2.00 to $4.00");
});
