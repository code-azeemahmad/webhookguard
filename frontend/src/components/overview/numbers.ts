export const COUNT = new Intl.NumberFormat("en");

/** Rounded down: a single failure must not look like 100%. */
export function percent(part: number, whole: number): string {
  return `${Math.floor((part * 1000) / whole) / 10}%`;
}

/** Of webhooks that are finished. Those that wait may still arrive. */
export function successRate({ delivered, dead }: { delivered: number; dead: number }): string {
  return delivered + dead ? percent(delivered, delivered + dead) : "–";
}
