import { expect, test } from "vitest";

import { safeNext } from "./redirect";

test.each(["/events?status=dead", "/endpoints/1"])("keeps the local path %s", (path) => {
  expect(safeNext(path)).toBe(path);
});

test.each([
  null,
  "",
  "https://evil.example",
  "//evil.example",
  "/\\evil.example",
  "/\t/evil.example",
  "javascript:alert(1)",
  "events",
])("refuses %j", (next) => {
  expect(safeNext(next)).toBe("/endpoints");
});
