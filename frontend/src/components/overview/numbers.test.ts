import { expect, test } from "vitest";

import { share, successRate } from "./numbers";

test("neither hides a single failure nor a single retry", () => {
  expect(successRate({ delivered: 9999, dead: 1 })).toBe("99.9%");
  expect(share(1, 2000)).toBe("<0.1%");
  expect(share(1, 1000)).toBe("0.1%");
  expect(share(7, 7)).toBe("100%");
});
