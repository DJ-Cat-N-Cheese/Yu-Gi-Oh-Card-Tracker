import "../../ui/chart/chart.css";

import { type PointerEvent, useCallback, useMemo, useState } from "react";

import { dayOf, longDate, money, shortDate } from "../../data/money";
import { ticks } from "../../ui/chart/geometry";
import { Fold } from "../../ui/Fold";

interface Point { day: number; cents: number }
interface Props {
  /** Of the cards, day by day. */
  value: readonly Point[];
  /** Paid less received, at the end of each month. */
  putIn: readonly Point[];
  from: number;
  to: number;
}
const HEIGHT = 300;
const HEIGHT_NARROW = 220;
const PHONE = 560;
const LABELS = 150;
/** Days without a value that the line may bridge; longer times stay empty. */
const GAP = 45;

/** The latest known on a day, or nothing before the first. */
const lastOn = (points: readonly Point[], day: number): Point | undefined => points.findLast((point) => point.day <= day);
const tick = (amount: number) => money(amount).replace(/\.00$/, "");
const euro = (cents: number) => money(cents / 100);

/** What the cards are worth beside what was put in. Exact figures with the pointer, the arrow keys, or as a table. */
export function ValueChart({ value, putIn, from, to }: Props) {
  const [width, setWidth] = useState(0);
  const [at, setAt] = useState<number>();
  const measure = useCallback((element: HTMLElement | null) => {
    if (!element) return;
    const observer = new ResizeObserver(() => setWidth(Math.floor(element.clientWidth)));
    setWidth(Math.floor(element.clientWidth));
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  const days = useMemo(() => [...new Set([...value, ...putIn].map(({ day }) => day))].toSorted((a, b) => a - b), [value, putIn]);
  const isPhone = width < PHONE;
  const height = isPhone ? HEIGHT_NARROW : HEIGHT;
  const cents = [...value, ...putIn].map((point) => point.cents);
  const steps = ticks(Math.min(0, ...cents) / 100, Math.max(1, ...cents) / 100);
  const [low, high] = [steps[0]!, steps.at(-1)!];
  const left = Math.max(...steps.map((one) => tick(one).length)) * 7 + 12;
  // Room for the longest of the amounts written after the lines: about 8.5 per letter of their type.
  const longest = Math.max(0, ...[value, putIn].map((points, line) => (points.length ? `${line ? "Put in" : "Value"} ${euro(points.at(-1)!.cents)}`.length : 0)));
  const right = Math.max(left + 40, width - (isPhone ? 10 : Math.max(LABELS, longest * 8.5 + 14)));
  const bottom = height - 26;
  const x = (day: number) => Math.round((left + ((day - from) / Math.max(1, to - from)) * (right - left)) * 10) / 10;
  const y = (amount: number) => Math.round((14 + ((high - amount / 100) / (high - low || 1)) * (bottom - 14)) * 10) / 10;
  const path = (points: readonly Point[]) => points.map((point, index) => `${index > 0 && point.day - points[index - 1]!.day <= GAP ? "L" : "M"}${x(point.day)} ${y(point.cents)}`).join("");
  // What was put in holds from the end of one month to the next: level, then a step. A slope would show amounts that
  // the pointer never reads, and that nobody ever had put in.
  const stairs = (points: readonly Point[]) => points.map((point, index) => (index ? `H${x(point.day)}V${y(point.cents)}` : `M${x(point.day)} ${y(point.cents)}`)).join("")
    + (points.length > 1 && points.at(-1)!.day < to ? `H${x(to)}` : "");
  const parts = value.reduce<Point[][]>((all, point) => {
    const part = all.at(-1);
    if (part && point.day - part.at(-1)!.day <= GAP) part.push(point);
    else all.push([point]);
    return all;
  }, []);
  const marks = Array.from({ length: isPhone ? 4 : 6 }, (_, index) => Math.round(from + ((to - from) * index) / (isPhone ? 3 : 5)));
  const lines = [
    { name: "Value", look: "main", points: value },
    { name: "Put in", look: "second", points: putIn },
  ].filter(({ points }) => points.length > 0);
  // Two labels at the same height would lie on each other.
  const ends = lines.map(({ name, points }) => ({ name, cents: points.at(-1)!.cents, y: y(points.at(-1)!.cents) + 5 })).toSorted((a, b) => a.y - b.y);
  if (ends.length === 2 && ends[1]!.y - ends[0]!.y < 20) ends[1]!.y = ends[0]!.y + 20;

  const place = at === undefined ? days.length - 1 : days.reduce((best, day, index) => (Math.abs(day - at) < Math.abs(days[best]! - at) ? index : best), 0);
  const day = days[place]!;
  const told = lines.flatMap(({ name, points }) => {
    const point = lastOn(points, day);
    return point ? [`${name} ${euro(point.cents)}`] : [];
  });
  const follow = (event: PointerEvent<HTMLElement>) => {
    const box = event.currentTarget.getBoundingClientRect();
    setAt(from + ((event.clientX - box.left - left) / (right - left)) * (to - from));
  };
  return (
    <div className="money-chart" ref={measure}>
      {width > 0 && (
        <div className="chart-plot" onPointerDown={follow} onPointerMove={follow} onPointerLeave={(event) => event.pointerType === "mouse" && setAt(undefined)}>
          <svg className="chart-svg" width={width} height={height} viewBox={`0 0 ${width} ${height}`} aria-hidden="true">
            {steps.map((one) => (
              <g key={one}>
                <path className={one === 0 ? "chart-grid chart-grid--zero" : "chart-grid"} d={`M${left} ${y(one * 100)}H${right}`} />
                <text x={left - 8} y={y(one * 100) + 4} textAnchor="end">{tick(one)}</text>
              </g>
            ))}
            {[...new Set(marks)].map((one, index, all) => <text key={one} x={x(one)} y={height - 6} textAnchor={index === 0 ? "start" : index === all.length - 1 ? "end" : "middle"}>{shortDate(dayOf(one))}</text>)}
            {parts.map((part) => <path key={part[0]!.day} className="money-area" d={`${path(part)}L${x(part.at(-1)!.day)} ${y(0)}L${x(part[0]!.day)} ${y(0)}Z`} />)}
            {lines.map(({ name, look, points }) => (
              <g key={name} className={`money-line money-line--${look}`}>
                <path d={look === "second" ? stairs(points) : path(points)} />
                {points.length === 1 && <circle cx={x(points[0]!.day)} cy={y(points[0]!.cents)} r="4" />}
              </g>
            ))}
            {!isPhone && ends.map((end) => <text key={end.name} className="money-end" x={right + 14} y={end.y}>{end.name} {euro(end.cents)}</text>)}
            {at !== undefined && <path className="chart-cursor" d={`M${x(day)} 14V${bottom}`} />}
          </svg>
          <input
            type="range" className="chart-slider" aria-label="Day in the chart" aria-valuetext={[longDate(dayOf(day)), ...told].join(", ")}
            min={0} max={Math.max(0, days.length - 1)} value={place} onChange={(event) => setAt(days[Number(event.target.value)])} onBlur={() => setAt(undefined)}
          />
          {at !== undefined && (
            <div className={x(day) > width / 2 ? "chart-tip chart-tip--left" : "chart-tip"} style={x(day) > width / 2 ? { right: width - x(day) + 12 } : { left: x(day) + 12 }} aria-hidden="true">
              <span>{longDate(dayOf(day))}</span>
              {told.map((text) => <b key={text}>{text}</b>)}
            </div>
          )}
        </div>
      )}
      {isPhone && width > 0 && <ul className="chart-legend" aria-label="Lines in the chart">{lines.map(({ name, look, points }) => <li key={name}><i className={`money-sample money-sample--${look}`} aria-hidden="true" />{name} <b>{euro(points.at(-1)!.cents)}</b></li>)}</ul>}
      <Fold title="As a table">
        {/* Focusable, because a part of the page that scrolls has to be reachable with the keyboard. */}
        {/* oxlint-disable-next-line jsx-a11y/no-noninteractive-tabindex */}
        <div className="chart-table" role="region" aria-label="Value and money put in, day by day" tabIndex={0}>
          <table className="money-table">
            <thead><tr><th scope="col">Day</th><th scope="col" className="num">Value</th><th scope="col" className="num">Put in</th></tr></thead>
            <tbody>
              {days.toReversed().map((one) => {
                const [worth, put] = [value, putIn].map((points) => points.find((point) => point.day === one));
                return <tr key={one}><td>{longDate(dayOf(one))}</td><td className="num">{worth ? euro(worth.cents) : ""}</td><td className="num">{put ? euro(put.cents) : ""}</td></tr>;
              })}
            </tbody>
          </table>
        </div>
      </Fold>
    </div>
  );
}
