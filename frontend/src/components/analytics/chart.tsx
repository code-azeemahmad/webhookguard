"use client";

import { type KeyboardEvent, type PointerEvent, useEffect, useId, useRef, useState } from "react";

import type { Scale } from "./scale";

const HEIGHT = 200;
const EDGE = { top: 10, right: 8, bottom: 26, left: 56 };
const PLOT_HEIGHT = HEIGHT - EDGE.top - EDGE.bottom;
const BASE = EDGE.top + PLOT_HEIGHT;
const WIDTH_BEFORE_MEASURING = 560;
const MAX_COLUMN = 24;
const GAP = 2;
const LEAST_HEIGHT = 2;
const LABEL_ROOM = 48;
const ROUNDING = 4;
const TOOLTIP_WIDTH = 224;

export type Series = {
  name: string;
  /** A text colour: marks are drawn in the current colour. */
  colour: string;
  values: (number | null)[];
};
type Props = {
  title: string;
  note?: string;
  kind: "columns" | "lines";
  series: Series[];
  scale: Scale;
  /** Names every part of the period in full. */
  parts: string[];
  /** Short names below the axis, by position. */
  labels: Map<number, string>;
  format: (value: number) => string;
  formatTick?: (value: number) => string;
  /** Said instead of an empty chart. */
  empty?: string | false;
};

/**
 * One value or more for each part of a period. For the keyboard and screen readers it is a slider
 * that goes through the parts; all values are in the table of the page too.
 */
export function Chart(props: Props) {
  const { title, note, series, kind, empty } = props;
  const id = useId();
  return (
    <section aria-labelledby={id} className="min-w-0 rounded border border-line bg-paper p-5">
      <h2 id={id} className="font-semibold">
        {title}
      </h2>
      {note && <p className="mt-0.5 text-sm text-muted">{note}</p>}
      {empty ? (
        <p className="py-16 text-center text-sm text-muted">{empty}</p>
      ) : (
        <>
          {series.length > 1 && (
            <ul className="mt-3 flex flex-wrap gap-x-5 gap-y-1 text-sm text-muted">
              {series.map(({ name, colour }) => (
                <li key={name} className="flex items-center gap-2">
                  <span
                    aria-hidden
                    className={`${colour} w-3 bg-current ${kind === "lines" ? "h-0.5" : "h-3 rounded-xs"}`}
                  />
                  {name}
                </li>
              ))}
            </ul>
          )}
          <Plot {...props} labelledBy={id} />
        </>
      )}
    </section>
  );
}

function Plot(props: Props & { labelledBy: string }) {
  const { kind, series, scale, parts, labels, format, formatTick = format, labelledBy } = props;
  const [frame, width] = useWidth();
  const [chosen, setActive] = useState<number | null>(null);
  const last = parts.length - 1;
  const active = chosen === null ? null : Math.min(chosen, last); // a shorter period may follow
  const band = Math.max(1, width - EDGE.left - EDGE.right) / parts.length;
  const middleOf = (index: number) => EDGE.left + (index + 0.5) * band;
  const heightOf = (value: number) => scale.at(value) * PLOT_HEIGHT;
  // Fewer labels where all would overlap.
  const fitting = Math.max(1, Math.floor((band * parts.length) / LABEL_ROOM));
  const every = Math.ceil(labels.size / fitting);
  const shownLabels = [...labels].filter((_, position) => position % every === 0);
  const textOf = (index: number) =>
    [parts[index], ...series.map((one) => `${one.name}: ${valueText(one, index, format)}`)].join(", ");

  const follow = (event: PointerEvent<HTMLDivElement>) => {
    const x = event.clientX - event.currentTarget.getBoundingClientRect().left;
    setActive(Math.min(last, Math.max(0, Math.floor((x - EDGE.left) / band))));
  };
  const leave = (event: PointerEvent<HTMLDivElement>) => {
    // A finger leaves after every tap. What has the focus keeps its values until it loses it.
    const focused = document.activeElement === event.currentTarget;
    if (event.pointerType !== "touch" && !focused) setActive(null);
  };
  const move = (event: KeyboardEvent) => {
    if (event.altKey || event.ctrlKey || event.metaKey) return; // the browser's own shortcuts
    const at = active ?? last;
    const target = {
      ArrowLeft: at - 1, ArrowDown: at - 1, ArrowRight: at + 1, ArrowUp: at + 1, Home: 0, End: last,
    }[event.key];
    if (event.key === "Escape") setActive(null);
    if (target === undefined) return;
    event.preventDefault();
    setActive(Math.min(last, Math.max(0, target)));
  };

  return (
    <div
      ref={frame}
      role="slider"
      tabIndex={0}
      aria-labelledby={labelledBy}
      aria-valuemin={0}
      aria-valuemax={last}
      aria-valuenow={active ?? last}
      aria-valuetext={textOf(active ?? last)}
      onKeyDown={move}
      onFocus={() => setActive((current) => current ?? last)}
      onBlur={() => setActive(null)}
      onPointerDown={follow}
      onPointerMove={follow}
      onPointerLeave={leave}
      className="relative mt-3 touch-pan-y"
    >
      <svg aria-hidden width={width} height={HEIGHT} className="block max-w-full text-xs">
        {active !== null && kind === "columns" && (
          <rect
            x={EDGE.left + active * band}
            y={EDGE.top}
            width={band}
            height={PLOT_HEIGHT}
            className="fill-wash"
          />
        )}
        {scale.ticks.map((tick) => (
          <g key={tick} transform={`translate(0 ${BASE - heightOf(tick)})`}>
            <line x1={EDGE.left} x2={width - EDGE.right} className="stroke-line" />
            <text x={EDGE.left - 8} dy="0.32em" textAnchor="end" className="fill-muted tabular-nums">
              {formatTick(tick)}
            </text>
          </g>
        ))}
        {shownLabels.map(([index, label]) => (
          <g key={index} transform={`translate(${EDGE.left + index * band} ${BASE})`}>
            <line y2={5} className="stroke-line" />
            <text y={18} textAnchor="middle" className="fill-muted tabular-nums">
              {label}
            </text>
          </g>
        ))}
        {active !== null && kind === "lines" && (
          <line
            x1={middleOf(active)}
            x2={middleOf(active)}
            y1={EDGE.top}
            y2={BASE}
            className="stroke-muted"
          />
        )}
        {kind === "columns"
          ? parts.map((_, index) => (
              <Column
                key={index}
                middle={middleOf(index)}
                width={Math.min(MAX_COLUMN, Math.max(1, band - GAP))}
                segments={series.map(({ colour, values }) => ({
                  colour,
                  height: heightOf(values[index] ?? 0),
                }))}
              />
            ))
          : series.map(({ name, colour, values }) => (
              <Line
                key={name}
                colour={colour}
                active={active}
                points={values.map((value, index) =>
                  value === null ? null : { x: middleOf(index), y: BASE - heightOf(value) },
                )}
              />
            ))}
      </svg>
      {active !== null && (
        <div
          aria-hidden
          className="pointer-events-none absolute top-0 z-10 rounded border border-line bg-paper p-3 text-sm shadow-md"
          style={{ width: TOOLTIP_WIDTH, left: tooltipLeft(middleOf(active), band, width) }}
        >
          <p className="text-muted">{parts[active]}</p>
          <ul className="mt-1.5 space-y-0.5">
            {series.map((one) => (
              <li key={one.name} className="flex items-center gap-2">
                <span className={`${one.colour} h-0.5 w-3 shrink-0 bg-current`} />
                <span className="font-semibold whitespace-nowrap tabular-nums">{valueText(one, active, format)}</span>
                <span className="text-muted">{one.name}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

function valueText({ values }: Series, index: number, format: (value: number) => string): string {
  const value = values[index] ?? null;
  return value === null ? "–" : format(value);
}

/** Beside the part it describes, on the side with room. */
function tooltipLeft(middle: number, band: number, width: number): number {
  const distance = band / 2 + 8;
  const right = middle + distance;
  const left = right + TOOLTIP_WIDTH <= width ? right : middle - distance - TOOLTIP_WIDTH;
  return Math.max(0, Math.min(left, width - TOOLTIP_WIDTH));
}

function useWidth() {
  const frame = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(WIDTH_BEFORE_MEASURING);
  useEffect(() => {
    if (!frame.current) return;
    const observer = new ResizeObserver(([entry]) => {
      if (entry) setWidth(Math.floor(entry.contentRect.width));
    });
    observer.observe(frame.current);
    return () => observer.disconnect();
  }, []);
  return [frame, width] as const;
}

type Segment = { colour: string; height: number };

/** Stacked from the bottom, with a gap between the segments. Only the top is rounded. */
function Column({ middle, width, segments }: { middle: number; width: number; segments: Segment[] }) {
  const shown = segments.filter(({ height }) => height > 0);
  const left = middle - width / 2;
  // One webhook stays visible, so a segment can be drawn taller than it is: the next starts there.
  const drawn = shown.map(({ height }, index) =>
    Math.max(LEAST_HEIGHT, height - (index ? GAP : 0)),
  );
  return shown.map(({ colour }, index) => {
    const tall = drawn[index]!;
    const bottom = BASE - drawn.slice(0, index).reduce((sum, below) => sum + below + GAP, 0);
    const round = index === shown.length - 1 ? Math.min(ROUNDING, tall, width / 2) : 0;
    return (
      <path
        key={colour}
        fill="currentColor"
        className={colour}
        d={`M${left} ${bottom}v${round - tall}q0 ${-round} ${round} ${-round}h${width - 2 * round}q${round} 0 ${round} ${round}v${tall - round}z`}
      />
    );
  });
}

type Point = { x: number; y: number };
type LineProps = { colour: string; points: (Point | null)[]; active: number | null };

/** Interrupted where there is no value. A value without neighbours is a dot. */
function Line({ colour, points, active }: LineProps) {
  const path = points
    .map((point, index) => point && `${points[index - 1] ? "L" : "M"}${point.x} ${point.y}`)
    .filter(Boolean)
    .join("");
  const dots = points.filter(
    (point, index) =>
      point && (index === active || (!points[index - 1] && !points[index + 1])),
  ) as Point[];
  return (
    <g className={colour}>
      <path
        d={path}
        fill="none"
        stroke="currentColor"
        strokeWidth={2}
        strokeLinejoin="round"
        strokeLinecap="round"
      />
      {dots.map(({ x, y }) => (
        <circle key={x} cx={x} cy={y} r={4} fill="currentColor" strokeWidth={2} className="stroke-paper" />
      ))}
    </g>
  );
}
