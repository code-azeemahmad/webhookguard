/** Where a value lies between the lower (0) and the upper (1) end of an axis. */
export type Scale = { ticks: number[]; at: (value: number) => number };

const MAX_STEPS = 4;
const SECOND = 1000;
const MINUTE = 60 * SECOND;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;
const TIMES = [
  1, 10, 100, SECOND, 10 * SECOND, MINUTE, 10 * MINUTE, HOUR, 6 * HOUR, DAY, 7 * DAY, 30 * DAY,
];

/** From zero, in round steps of whole webhooks. */
export function countScale(max: number): Scale {
  const wanted = Math.max(1, max / MAX_STEPS);
  const power = 10 ** Math.floor(Math.log10(wanted));
  const step = [1, 2, 5, 10].map((n) => n * power).find((n) => n >= wanted)!;
  const steps = Math.max(1, Math.ceil(max / step));
  return {
    ticks: Array.from({ length: steps + 1 }, (_, index) => index * step),
    at: (value) => value / (steps * step),
  };
}

/** Logarithmic: retries take thousands of times as long as a first attempt. */
export function timeScale(values: number[]): Scale {
  const least = Math.max(TIMES[0]!, Math.min(...values));
  const most = Math.max(least, ...values);
  const from = TIMES.findLastIndex((time) => time <= least);
  const found = TIMES.findIndex((time) => time >= most);
  const last = TIMES.length - 1;
  const to = Math.min(last, Math.max(from + 1, found < 0 ? last : found));
  const first = Math.min(from, to - 1);
  const ticks = TIMES.slice(first, to + 1);
  const [low, high] = [Math.log(ticks[0]!), Math.log(ticks.at(-1)!)];
  return {
    ticks,
    at: (value) => (Math.min(high, Math.log(Math.max(ticks[0]!, value))) - low) / (high - low),
  };
}
