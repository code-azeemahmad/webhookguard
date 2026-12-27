export const COUNT = new Intl.NumberFormat("en");

/** Rounded down: a single failure must not look like 100%. */
export function percent(part: number, whole: number): string {
  return `${Math.floor((part * 1000) / whole) / 10}%`;
}

/** Of something that happened: a few of many are not "0%". */
export function share(part: number, whole: number): string {
  return part * 1000 < whole ? "<0.1%" : percent(part, whole);
}

/** Of webhooks that are finished. Those that wait may still arrive. */
export function successRate({ delivered, dead }: { delivered: number; dead: number }): string {
  return delivered + dead ? percent(delivered, delivered + dead) : "–";
}
