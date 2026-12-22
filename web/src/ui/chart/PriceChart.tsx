import "../Table.css";
import "./chart.css";

import { type PointerEvent, type ReactNode, useCallback, useId, useMemo, useState } from "react";

import { dayNumber, dayOf, longDate, money, today as dayToday } from "../../data/money";
import { Button } from "../Button";
import { CheckBox } from "../Field";
import { Fold } from "../Fold";
import { Segmented } from "../Segmented";
import { draw, type Drawing } from "./geometry";
import { buildModel, type Choice, dayText, daysOf, eventText, eventWord, firstRange, type Panel, type RangeDays, valueText, type View } from "./model";
import type { PriceEvent, PriceHistory } from "./types";

const RANGES: { value: `${RangeDays}`; label: string }[] = [
  { value: "30", label: "30 days" }, { value: "90", label: "90 days" }, { value: "365", label: "1 year" }, { value: "0", label: "All" },
];
const HEIGHT = 245;
const HEIGHT_NARROW = 205;
const HEIGHT_SECOND = 170;
const OLD_AFTER_DAYS = 2;

export interface PriceChartProps {
  history: PriceHistory;
  /** Name of the card or product, for screen readers. */
  name: string;
  /** Which printing: `DS10-EN001 · Ultra Rare`. */
  label: string;
  /** One sentence on why the newest price is uncertain. */
  why?: string | undefined;
  onEnterPrice?: (() => void) | undefined;
  /** Day of today, for tests. */
  today?: string;
}

/** Price history of a printing or a product. See docs/Architecture.md for what the lines, bands and dots mean. */
export function PriceChart({ history, name, label, why, onEnterPrice, today = dayToday() }: PriceChartProps) {
  const [choice, setChoice] = useState<Choice>(() => ({ range: firstRange(history, today), view: "euro", converted: false, sources: false }));
  const [width, setWidth] = useState(0);
  const model = useMemo(() => buildModel(history, choice, today), [history, choice, today]);
  const measure = useCallback((element: HTMLElement | null) => {
    if (!element) return;
    const observer = new ResizeObserver(() => setWidth(Math.floor(element.clientWidth)));
    setWidth(Math.floor(element.clientWidth));
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  const { latest, change, can, from, to } = model;
  const drawings = useMemo(
    () => (width === 0 ? [] : model.panels.map((panel, index) => ({ panel, drawing: draw(panel, model.from, model.to, width, index > 0 ? HEIGHT_SECOND : width < 520 ? HEIGHT_NARROW : HEIGHT) }))),
    [model, width],
  );
  const visible = drawings.flatMap(({ panel, drawing }) => (drawing ? [{ panel, drawing }] : []));
  const view: View = (choice.view === "dollar" && can.dollar) || (choice.view === "compare" && can.compare) ? choice.view : "euro";
  const views: { value: View; label: string; disabled?: boolean }[] = [
    { value: "euro", label: "Euro" }, { value: "dollar", label: "US dollar" }, { value: "compare", label: "Compare", disabled: !can.compare },
  ];

  return (
    <section className="chart" aria-label={`Price history, ${label}`} ref={measure}>
      <div className="chart-head">
        <div><h2>Price history</h2><small>{label}</small></div>
        {latest && <Segmented label="Time" value={`${choice.range}`} options={RANGES} onChange={(range) => setChoice({ ...choice, range: Number(range) as RangeDays })} />}
      </div>
      {latest && (
        <p className="chart-now">
          <b>{valueText(latest.point, latest.unit, latest.range)}</b>
          <span>
            {to - latest.point.day > OLD_AFTER_DAYS ? `Last price ${longDate(dayOf(latest.point.day))}`
              : change ? `${change.amount < 0 ? "−" : "+"}${money(Math.abs(change.amount), latest.unit)} since ${longDate(dayOf(change.since))}`
                : latest.range ? "" : "First price"}
          </span>
        </p>
      )}
      <div className="chart-place">
        {!latest ? (
          <Nothing title="No price yet" action={onEnterPrice && <Button small onClick={onEnterPrice}>Enter a price</Button>}>
            None of the sources lists it. OpenYuGi checks again every day.
          </Nothing>
        ) : width > 0 && visible.length === 0 ? (
          <Nothing title={`No price in these ${choice.range} days`} action={<Button small onClick={() => setChoice({ ...choice, range: 0 })}>Show all</Button>}>
            Last price {longDate(dayOf(latest.point.day))}: {valueText(latest.point, latest.unit, latest.range)}.
          </Nothing>
        ) : visible.map(({ panel, drawing }, index) => (
          <div key={panel.unit}>
            {(visible.length > 1 || view !== "euro" || panel.unit !== "EUR") && <h3>{panel.title}</h3>}
            <Plot panel={panel} drawing={drawing} from={from} to={to} name={`${name}, ${label}, ${panel.title}`} />
            {index === 0 && model.euroSince !== undefined && <p className="chart-note">European prices recorded since {longDate(dayOf(model.euroSince))}. The line grows by one point a day.</p>}
          </div>
        ))}
      </div>
      <Legend panels={visible.map(({ panel }) => panel)} from={from} />
      {latest?.range ? <p className="chart-note"><b>Not sure which version this is.</b> The price follows once the match is confirmed.</p>
        : latest?.point.confidence === "low" && why && <p className="chart-note"><b>Uncertain price.</b> {why}</p>}
      {(can.dollar || can.sources || can.converted) && (
        <div className="chart-choices">
          {can.dollar && <Segmented label="Show" value={view} options={views} onChange={(next) => setChoice({ ...choice, view: next })} />}
          {view === "euro" && can.sources && <CheckBox label="Each source" checked={choice.sources} onChange={(event) => setChoice({ ...choice, sources: event.target.checked })} />}
          {view === "euro" && can.converted && <CheckBox label="US price in EUR" checked={choice.converted} onChange={(event) => setChoice({ ...choice, converted: event.target.checked })} />}
        </div>
      )}
      {visible.length > 0 && <Fold title="As a table"><DayTable panels={visible.map(({ panel }) => panel)} from={from} /></Fold>}
    </section>
  );
}

function Nothing({ title, children, action }: { title: string; children: ReactNode; action: ReactNode }) {
  return <div className="chart-none"><b>{title}</b><span>{children}</span>{action}</div>;
}

const nearest = (days: number[], wanted: number): number => days.reduce((best, day) => (Math.abs(day - wanted) < Math.abs(best - wanted) ? day : best), days[0] ?? 0);

/** One panel with its cursor. A hidden slider gives it the keyboard and a value to read out. */
function Plot({ panel, drawing, from, to, name }: { panel: Panel; drawing: Drawing; from: number; to: number; name: string }) {
  const days = useMemo(() => daysOf([panel], from), [panel, from]);
  const [at, setAt] = useState<{ day: number; pointer: boolean }>();
  const step = at ? days.indexOf(at.day) : -1;
  const place = step < 0 ? days.length - 1 : step;
  const day = days[place] ?? to;
  const spoken = dayText(panel, day);
  const shown = at && step >= 0 ? dayText(panel, at.day, at.pointer ? (to - from) / 140 : 0) : undefined;
  const point = at && !panel.lines[0].range ? panel.lines[0].points.find((candidate) => candidate.day === at.day) : undefined;
  const follow = (event: PointerEvent<HTMLElement>) => {
    const box = event.currentTarget.getBoundingClientRect();
    setAt({ day: nearest(days, drawing.dayAt(event.clientX - box.left)), pointer: true });
  };
  const x = drawing.x(day);
  return (
    <div className="chart-plot" onPointerDown={follow} onPointerMove={follow} onPointerLeave={(event) => event.pointerType === "mouse" && setAt(undefined)}>
      <Picture drawing={drawing}>
        {shown && <path className="chart-cursor" d={`M${x} 14V${drawing.bottom}`} />}
        {shown && point && <circle className="chart-at" cx={x} cy={drawing.y(point.value)} r="5" />}
      </Picture>
      <input
        type="range"
        className="chart-slider"
        aria-label={`Day in the chart of ${name}`}
        aria-valuetext={[spoken.day, spoken.value, ...spoken.more].join(", ")}
        min={0}
        max={Math.max(0, days.length - 1)}
        value={place}
        onChange={(event) => setAt({ day: days[Number(event.target.value)] ?? to, pointer: false })}
        onFocus={(event) => event.target.matches(":focus-visible") && setAt({ day, pointer: false })}
        onBlur={() => setAt(undefined)}
      />
      {shown && (
        <div className={x > drawing.width / 2 ? "chart-tip chart-tip--left" : "chart-tip"} style={x > drawing.width / 2 ? { right: drawing.width - x + 12 } : { left: x + 12 }} aria-hidden="true">
          <b>{shown.value}</b>
          <span>{shown.day}</span>
          {shown.more.map((text) => <span key={text}>{text}</span>)}
        </div>
      )}
    </div>
  );
}

function Picture({ drawing, children }: { drawing: Drawing; children: ReactNode }) {
  const { width, height, left, right, bottom } = drawing;
  return (
    <svg className="chart-svg" width={width} height={height} viewBox={`0 0 ${width} ${height}`} aria-hidden="true">
      {drawing.gaps.map((gap) => (
        <g key={gap.x}>
          <rect className="chart-gap" x={gap.x} y={14} width={gap.width} height={bottom - 14} />
          {gap.width > 64 && <text x={gap.x + gap.width / 2} y={30} textAnchor="middle">no price</text>}
        </g>
      ))}
      {drawing.yTicks.map((tick) => (
        <g key={tick.text}>
          <path className={tick.zero ? "chart-grid chart-grid--zero" : "chart-grid"} d={`M${left} ${tick.y}H${right}`} />
          <text x={left - 8} y={tick.y + 4} textAnchor="end">{tick.text}</text>
        </g>
      ))}
      {drawing.xTicks.map((tick) => <text key={tick.x} x={tick.x} y={height - 6} textAnchor={tick.anchor}>{tick.text}</text>)}
      {drawing.lines.map((line, index) => (
        <g key={index} className={`chart-line chart-line--${line.look}${line.dashed ? " chart-line--dashed" : ""}`}>
          {line.pieces.map((piece, number) => piece.band && <path key={number} className="chart-band" d={piece.band} />)}
          {line.pieces.map((piece, number) => piece.line && <path key={number} className={`chart-stroke chart-stroke--${piece.confidence}`} d={piece.line} />)}
          {line.dots.map((dot) => <circle key={dot.x} className="chart-dot" cx={dot.x} cy={dot.y} r="4" />)}
        </g>
      ))}
      {drawing.averages.map((bar) => <path key={`${bar.x1}/${bar.x2}`} className="chart-average" d={`M${bar.x1} ${bar.y}H${bar.x2}`} />)}
      {drawing.archived.map((dot) => <circle key={dot.x} className="chart-archived" cx={dot.x} cy={dot.y} r="4.5" />)}
      {drawing.marks.map((mark) => (
        <g key={`${mark.x}/${mark.type}`} transform={`translate(${mark.x} ${mark.y})`}>
          <EventMark type={mark.type} />
          {mark.count > 1 && <text className="chart-count" x={11} y={4}>{mark.count}</text>}
        </g>
      ))}
      {children}
    </svg>
  );
}

function EventMark({ type }: { type: PriceEvent["type"] }) {
  if (type === "purchase") return <circle className="chart-mark chart-mark--purchase" r="6" />;
  if (type === "sale") return <path className="chart-mark chart-mark--sale" d="M0 -8L8 0L0 8L-8 0Z" />;
  return <rect className="chart-mark chart-mark--opening" x="-6" y="-6" width="12" height="12" rx="2" />;
}

const sample = (className: string, content: ReactNode) => <svg className={className} width="22" height="16" viewBox="-11 -8 22 16" aria-hidden="true">{content}</svg>;

function Legend({ panels, from }: { panels: Panel[]; from: number }) {
  const lines = panels.flatMap((panel) => panel.lines);
  const main = panels[0]?.lines[0];
  const inTime = main?.points.filter((point) => point.day >= from) ?? [];
  const has = (confidence: string) => !main?.range && inTime.some((point) => point.confidence === confidence);
  const events = new Set(panels.flatMap((panel) => panel.events).filter((event) => dayNumber(event.date) >= from).map((event) => event.type));
  const entries: [string, ReactNode][] = [
    ...(lines.length > 1 ? lines.filter((line) => !line.range).map((line): [string, ReactNode] => [line.name, sample(`chart-line chart-line--${line.look}${line.dashed ? " chart-line--dashed" : ""}`, <path className="chart-stroke" d="M-11 0H11" />)]) : []),
    ...(lines.some((line) => line.range) ? [["Range of all versions that could be meant", sample("chart-line chart-line--main", <rect className="chart-band" x="-9" y="-6" width="18" height="12" />)] as [string, ReactNode]] : []),
    ...(has("medium") ? [["≈ Sources differ", sample("chart-line chart-line--main", <rect className="chart-band" x="-9" y="-6" width="18" height="12" />)] as [string, ReactNode]] : []),
    ...(has("low") ? [["Uncertain", sample("chart-line chart-line--main", <path className="chart-stroke chart-stroke--low" d="M-9 0H11" />)] as [string, ReactNode]] : []),
    ...(panels.some((panel) => panel.archived.some((point) => point.day >= from)) ? [["Single archived price", sample("", <circle className="chart-archived" r="4.5" />)] as [string, ReactNode]] : []),
    ...(panels.some((panel) => panel.averages.some((point) => point.day >= from)) ? [["Average of the days covered", sample("", <path className="chart-average" d="M-8 0H8" />)] as [string, ReactNode]] : []),
    ...[...events].map((type): [string, ReactNode] => [eventWord(type), sample("", <EventMark type={type} />)]),
  ];
  if (entries.length === 0) return null;
  return <ul className="chart-legend" aria-label="Signs in the chart">{entries.map(([text, picture]) => <li key={text}>{picture}{text}</li>)}</ul>;
}

/** All days with a price or an event, newest first. */
function DayTable({ panels, from }: { panels: Panel[]; from: number }) {
  const id = useId();
  const columns = panels.flatMap((panel) => panel.lines.map((line) => ({ line, unit: panel.unit, name: panels.length > 1 ? `${line.name}, ${panel.unit}` : line.name })));
  const archived = panels.flatMap((panel) => panel.archived.map((point) => ({ point, unit: panel.unit })));
  const events = panels.flatMap((panel) => panel.events);
  return (
    // Focusable, because a part of the page that scrolls has to be reachable with the keyboard.
    // oxlint-disable-next-line jsx-a11y/no-noninteractive-tabindex
    <div className="chart-table" role="region" aria-labelledby={id} tabIndex={0}>
      <table className="table">
        <caption className="sr" id={id}>Prices of every day</caption>
        <thead><tr><th scope="col">Day</th>{columns.map((column) => <th key={column.name} scope="col" className="num">{column.name}</th>)}<th scope="col">Also</th></tr></thead>
        <tbody>
          {daysOf(panels, from).toReversed().map((day) => (
            <tr key={day}>
              <th scope="row">{longDate(dayOf(day))}</th>
              {columns.map(({ line, unit, name }) => {
                const point = line.points.find((candidate) => candidate.day === day);
                return <td key={name} className="num">{point && valueText(point, unit, line.range)}</td>;
              })}
              <td>{[...archived.filter(({ point }) => point.day === day).map(({ point, unit }) => `Archived ${money(point.value, unit)}`), ...events.filter((event) => dayNumber(event.date) === day).map(eventText)].join(", ")}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
