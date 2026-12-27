import { expect, test } from "vitest";

import { countScale, timeScale } from "./scale";

test.each([
  [0, [0, 1]],
  [1, [0, 1]],
  [3, [0, 1, 2, 3]],
  [4, [0, 1, 2, 3, 4]],
  [5, [0, 2, 4, 6]],
  [18, [0, 5, 10, 15, 20]],
  [40, [0, 10, 20, 30, 40]],
  [41, [0, 20, 40, 60]],
  [12_345, [0, 5000, 10_000, 15_000]],
])("counts up to %i get whole, round steps", (max, ticks) => {
  const scale = countScale(max);
  expect(scale.ticks).toEqual(ticks);
  expect(scale.at(0)).toBe(0);
  expect(scale.at(max)).toBeLessThanOrEqual(1);
});

test.each([
  [[840, 185_000], [100, 1000, 10_000, 60_000, 600_000]],
  [[0, 0], [1, 10]], // no time at all still has an axis
  [[1000], [1000, 10_000]],
  [[40 * 86_400_000], [7 * 86_400_000, 30 * 86_400_000]], // longer than webhooks are kept
])("times %j lie on the axis", (values, ticks) => {
  const scale = timeScale(values);
  expect(scale.ticks).toEqual(ticks);
  for (const value of values) {
    expect(scale.at(value)).toBeGreaterThanOrEqual(0);
    expect(scale.at(value)).toBeLessThanOrEqual(1);
  }
});

test("a time axis is logarithmic", () => {
  const { at } = timeScale([1, 100]);
  expect(at(10)).toBeCloseTo(0.5);
});
