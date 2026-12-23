import { useQuery } from "@tanstack/react-query";

import { dayNumber } from "../../data/money";
import { historyQuery } from "../../data/products";

const WIDTH = 184;
const HEIGHT = 28;

/** How the price went, without figures. The whole history is one press away. */
export function Sparkline({ product }: { product: string }) {
  const { data } = useQuery(historyQuery(product));
  const line = data?.series.find(({ kind }) => kind === "combined") ?? data?.series[0];
  const points = line?.points.flatMap(({ date, value }) => (value === null ? [] : [{ day: dayNumber(date), value }])) ?? [];
  if (points.length < 2) return <span className="sealed-spark" />;
  const [first, last] = [points[0]!.day, points.at(-1)!.day];
  const values = points.map(({ value }) => value);
  const [low, high] = [Math.min(...values), Math.max(...values)];
  const at = ({ day, value }: { day: number; value: number }) =>
    `${(((day - first) / Math.max(1, last - first)) * WIDTH).toFixed(1)},${(HEIGHT - 2 - ((value - low) / (high - low || 1)) * (HEIGHT - 4)).toFixed(1)}`;
  return <svg className="sealed-spark" viewBox={`0 0 ${WIDTH} ${HEIGHT}`} preserveAspectRatio="none" aria-hidden="true"><polyline points={points.map(at).join(" ")} /></svg>;
}
