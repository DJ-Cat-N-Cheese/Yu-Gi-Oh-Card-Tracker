import { dayNumber, dayOf } from "../../data/money";
import type { PriceHistory, PricePoint, PriceSeries } from "./types";

/** Fictional prices for /dev/components and the tests. */
export const SAMPLE_TODAY = "2026-12-22";
const end = dayNumber(SAMPLE_TODAY);

export function samplePoint(daysAgo: number, value: number, more: Partial<PricePoint> = {}): PricePoint {
  return { date: dayOf(end - daysAgo), value, low: null, high: null, confidence: "high", ...more };
}

export function sampleSeries(more: Partial<PriceSeries> & { points: PricePoint[] }): PriceSeries {
  return { id: "eur", item_ref: "printing:1", source: "Source A", currency: "EUR", kind: "combined", starts_on: null, link_confirmed: true, ...more };
}

export const sampleHistory = (series: PriceSeries[], events: PriceHistory["events"] = []): PriceHistory => ({ series, events, revision: "1", rule_version: "1" });

const wave = (day: number) => Math.round((14 + 3 * Math.sin(day / 17) + day / 60) * 100) / 100;
const year = Array.from({ length: 240 }, (_, index) => 239 - index);
const euro = year.filter((ago) => ago < 100 || ago > 130).map((ago) => {
  const value = wave(240 - ago);
  if (ago < 12) return samplePoint(ago, value, { confidence: "low", low: value * 0.7, high: value * 1.5 });
  if (ago < 45) return samplePoint(ago, value, { confidence: "medium", low: value * 0.88, high: value * 1.15 });
  return samplePoint(ago, value);
});
const dollar = sampleSeries({ id: "usd", source: "Source B", currency: "USD", kind: "trend", points: year.map((ago) => samplePoint(ago, wave(255 - ago) * 1.1)) });
const converted = sampleSeries({ id: "conv", source: "Source B", kind: "converted", points: year.map((ago) => samplePoint(ago, wave(255 - ago))) });

export const SAMPLES: { title: string; history: PriceHistory }[] = [
  { title: "Several sources, events and a gap", history: sampleHistory([sampleSeries({ points: euro }), dollar, converted], [
    { date: dayOf(end - 200), type: "purchase", quantity: 2, amount: 11.5, currency: "EUR" },
    { date: dayOf(end - 60), type: "sale", quantity: 1, amount: 17, currency: "EUR" },
    { date: dayOf(end - 60), type: "purchase", quantity: 1, amount: null, currency: "EUR" },
    { date: dayOf(end - 115), type: "opening", quantity: 1, amount: null, currency: "EUR" },
  ]) },
  { title: "Euro prices only since a few days", history: sampleHistory([sampleSeries({ points: euro.slice(-9).map((point) => ({ ...point, confidence: "high" as const })) }), dollar]) },
  { title: "Not sure which version", history: sampleHistory([sampleSeries({ link_confirmed: false, points: year.slice(-80).map((ago) => samplePoint(ago, wave(240 - ago), { low: 4 + ago / 40, high: 31 - ago / 30, confidence: "low" })) }), dollar, converted]) },
  { title: "Nothing for a long time", history: sampleHistory([sampleSeries({ points: [samplePoint(420, 9), samplePoint(410, 9.5)] })]) },
  { title: "No price at all", history: sampleHistory([]) },
];
